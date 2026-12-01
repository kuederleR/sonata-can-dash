"""Rsync push to dev Mac and dry-run sync refresh."""

from __future__ import annotations

import logging
import re
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from recorder.files import SegmentStore, SyncLedger, _dir_size, resolve_segment_dir

if TYPE_CHECKING:
    from recorder.config import RecorderConfig

log = logging.getLogger(__name__)

_SSH_HINT = (
    "SSH must work without a password (the service uses BatchMode=yes). "
    "On the Jetson, as the same user that runs the dashboard: "
    "ssh-copy-id YOUR_USER@MAC_LAN_IP — after Mac Remote Login is on."
)


def _format_rsync_failure(code: int, lines: list[str]) -> str:
    interesting = [
        ln
        for ln in lines
        if ln
        and (
            ln.startswith("rsync:")
            or ln.startswith("ssh:")
            or "Permission denied" in ln
            or "Connection refused" in ln
            or "Could not resolve" in ln
            or "No route to host" in ln
        )
    ]
    tail = "\n".join(interesting[-5:]) if interesting else "\n".join(lines[-5:])
    msg = tail.strip() or f"rsync exited {code}"
    if code == 255:
        msg = f"{msg}\n\n{_SSH_HINT}"
    return msg


def _ssh_argv(cfg: RecorderConfig) -> list[str]:
    port = str(cfg.sync_port or 22)
    user = (cfg.sync_user or "").strip()
    host = (cfg.sync_host or "").strip()
    if not host:
        raise ValueError("sync_host is not configured")
    if "@" in host:
        raise ValueError("sync_host should be IP or hostname only (put user in sync_user)")
    target = f"{user}@{host}" if user else host
    return [
        "ssh",
        "-p",
        port,
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "StrictHostKeyChecking=accept-new",
        target,
        "echo",
        "sonata-ok",
    ]


def test_ssh(cfg: RecorderConfig) -> str:
    """Return success message or raise RuntimeError with stderr."""
    argv = _ssh_argv(cfg)
    try:
        out = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"ssh test failed: {exc}") from exc
    if out.returncode != 0:
        detail = (out.stderr or out.stdout or "").strip()
        raise RuntimeError(
            f"ssh failed (code {out.returncode}): {detail}\n\n{_SSH_HINT}"
        )
    body = (out.stdout or "").strip()
    if "sonata-ok" not in body:
        raise RuntimeError(f"unexpected ssh response: {body!r}\n\n{_SSH_HINT}")
    return f"SSH OK to {(cfg.sync_user or '') + '@' if cfg.sync_user else ''}{cfg.sync_host}"


_PROGRESS_RE = re.compile(
    r"^\s*([\d,]+)\s+(\d+)%\s+[\d.]+\w+/s\s+(\S+)",
)


@dataclass
class TransferStatus:
    running: bool = False
    sent_bytes: int = 0
    total_bytes: int = 0
    current: str = ""
    error: str | None = None
    segment_ids: list[str] = field(default_factory=list)


class TransferManager:
    def __init__(
        self,
        get_config: Callable[[], RecorderConfig],
        get_store: Callable[[], SegmentStore],
        ledger: SyncLedger | None = None,
    ) -> None:
        self._get_config = get_config
        self._get_store = get_store
        self._ledger = ledger or SyncLedger()
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._thread: threading.Thread | None = None
        self._status = TransferStatus()
        self._pending_ids: list[str] = []

    @property
    def ledger(self) -> SyncLedger:
        return self._ledger

    def status_dict(self) -> dict:
        with self._lock:
            return asdict(self._status)

    def _ssh_e_option(self, cfg: RecorderConfig) -> str:
        port = cfg.sync_port or 22
        return (
            f"ssh -p {port} -o BatchMode=yes -o ConnectTimeout=30 "
            f"-o StrictHostKeyChecking=accept-new"
        )

    def _rsync_dest(self, cfg: RecorderConfig) -> str:
        user = (cfg.sync_user or "").strip()
        host = (cfg.sync_host or "").strip()
        if "@" in host:
            raise ValueError("sync_host should be IP/hostname only (not user@host)")
        dest = (cfg.sync_dest or "~/sonata-recordings").strip()
        if user:
            return f"{user}@{host}:{dest}/"
        return f"{host}:{dest}/"

    def _dest_fingerprint(self, cfg: RecorderConfig) -> str:
        return f"{cfg.sync_user}@{cfg.sync_host}:{cfg.sync_dest}"

    def start_transfer(self, segment_ids: list[str]) -> None:
        cfg = self._get_config()
        if not cfg.sync_host.strip():
            raise ValueError("sync_host is not configured")
        store = self._get_store()
        for sid in segment_ids:
            store.assert_mutable(sid)

        with self._lock:
            if self._status.running:
                raise RuntimeError("transfer already running")

        total = 0
        root = store.root.resolve()
        paths: list[str] = []
        for sid in segment_ids:
            seg_dir = resolve_segment_dir(root, sid)
            total += _dir_size(seg_dir)
            paths.append(sid + "/")

        with self._lock:
            self._status = TransferStatus(
                running=True,
                total_bytes=total,
                segment_ids=list(segment_ids),
            )
            self._pending_ids = list(segment_ids)

        self._thread = threading.Thread(
            target=self._run_rsync,
            args=(cfg, root, paths),
            name="rsync-push",
            daemon=True,
        )
        self._thread.start()

    def cancel(self) -> None:
        with self._lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    def refresh_sync(self) -> set[str]:
        cfg = self._get_config()
        if not cfg.sync_host.strip():
            raise ValueError("sync_host is not configured")
        store = self._get_store()
        root = store.root.resolve()
        dest = self._rsync_dest(cfg)
        ssh_cmd = self._ssh_e_option(cfg)
        # Compare each finished segment directory
        already: set[str] = set()
        for day_dir in sorted(root.iterdir()) if root.is_dir() else []:
            if not day_dir.is_dir():
                continue
            for stamp_dir in day_dir.iterdir():
                if not stamp_dir.is_dir():
                    continue
                sid = f"{day_dir.name}/{stamp_dir.name}"
                from recorder.files import is_recording, SEGMENT_ID_RE

                if not SEGMENT_ID_RE.match(sid) or is_recording(stamp_dir):
                    continue
                rel = f"{sid}/"
                argv = [
                    "rsync",
                    "-a",
                    "--dry-run",
                    "--itemize-changes",
                    "-e",
                    ssh_cmd,
                    str(root / rel),
                    dest,
                ]
                try:
                    out = subprocess.run(
                        argv,
                        capture_output=True,
                        text=True,
                        timeout=120,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise RuntimeError(f"dry-run failed: {exc}") from exc
                if out.returncode != 0:
                    log.warning("dry-run for %s: %s", sid, out.stderr.strip())
                    continue
                # No lines starting with >f or cd means nothing to send
                would_send = any(
                    line.startswith(">") or line.startswith("c")
                    for line in out.stdout.splitlines()
                    if line.strip()
                )
                if not would_send:
                    already.add(sid)

        fp = self._dest_fingerprint(cfg)
        sizes = {}
        for sid in already:
            try:
                sizes[sid] = _dir_size(resolve_segment_dir(root, sid))
            except OSError:
                sizes[sid] = 0
        self._ledger.apply_refresh(already, fp)
        for sid, size in sizes.items():
            if sid in self._ledger.synced_ids():
                self._ledger.mark_synced(sid, size_bytes=size, dest=fp)
        return self._ledger.synced_ids()

    def _run_rsync(self, cfg: RecorderConfig, root: Path, rel_paths: list[str]) -> None:
        ssh_cmd = self._ssh_e_option(cfg)
        dest = self._rsync_dest(cfg)
        sources = [str(root / p) for p in rel_paths]
        argv = [
            "rsync",
            "-a",
            "--partial",
            "--info=progress2",
            "-e",
            ssh_cmd,
            *sources,
            dest,
        ]
        log_lines: list[str] = []
        try:
            with self._lock:
                self._proc = subprocess.Popen(
                    argv,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                proc = self._proc
            assert proc.stdout is not None
            for line in proc.stdout:
                line = line.rstrip()
                log_lines.append(line)
                m = _PROGRESS_RE.match(line)
                if m:
                    sent = int(m.group(1).replace(",", ""))
                    current = m.group(3)
                    with self._lock:
                        self._status.sent_bytes = sent
                        self._status.current = current
            code = proc.wait()
            if code != 0:
                err_text = _format_rsync_failure(code, log_lines)
                raise RuntimeError(err_text)
            fp = self._dest_fingerprint(cfg)
            for sid in self._pending_ids:
                try:
                    sz = _dir_size(resolve_segment_dir(root, sid))
                except OSError:
                    sz = 0
                self._ledger.mark_synced(sid, size_bytes=sz, dest=fp)
        except Exception as exc:  # noqa: BLE001
            log.exception("transfer failed")
            with self._lock:
                self._status.error = str(exc)
        finally:
            with self._lock:
                self._status.running = False
                self._proc = None