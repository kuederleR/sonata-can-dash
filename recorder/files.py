"""Recording segment listing, path jail, delete, thumbnails, sync ledger."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tarfile
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from recorder.config import default_config_path
from recorder.session import RECORDING_MARKER

log = logging.getLogger(__name__)

SEGMENT_ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}/\d{8}T\d{6}Z$")
ALLOWED_FILES = frozenset({"segment.json", "video.mp4", "can.jsonl", "frames.jsonl", "thumb.jpg"})
THUMB_NAME = "thumb.jpg"
THUMB_WIDTH = 320


class PathEscapeError(ValueError):
    pass


class RecordingLockedError(ValueError):
    pass


@dataclass
class SegmentInfo:
    id: str
    day: str
    stamp: str
    size_bytes: int
    duration_s: float | None
    clean: bool | None
    recording: bool
    synced: bool
    has_video: bool
    has_thumb: bool
    files: list[str] = field(default_factory=list)


def default_synced_path() -> Path:
    return default_config_path().parent / "synced.json"


def resolve_segment_dir(root: Path, segment_id: str) -> Path:
    if not SEGMENT_ID_RE.match(segment_id):
        raise PathEscapeError(f"invalid segment id: {segment_id}")
    rel = Path(*segment_id.split("/"))
    target = (root / rel).resolve()
    root_resolved = root.resolve()
    if not str(target).startswith(str(root_resolved) + os.sep) and target != root_resolved:
        raise PathEscapeError("segment path escapes output root")
    if not target.is_dir():
        raise FileNotFoundError(segment_id)
    return target


def is_recording(segment_dir: Path) -> bool:
    return (segment_dir / RECORDING_MARKER).is_file()


def _dir_size(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


def _read_segment_meta(segment_dir: Path) -> tuple[float | None, bool | None]:
    meta_path = segment_dir / "segment.json"
    if not meta_path.is_file():
        return None, None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        dur = meta.get("duration_s")
        clean = meta.get("clean")
        return (float(dur) if dur is not None else None), (bool(clean) if clean is not None else None)
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None, None


class SyncLedger:
    """Persists which segments were successfully rsynced to the dev machine."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or default_synced_path()
        self._data: dict[str, Any] = {"version": 1, "dest_fingerprint": "", "segments": {}}
        self._load()

    def _load(self) -> None:
        if not self._path.is_file():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("segments"), dict):
                self._data = raw
        except (OSError, json.JSONDecodeError):
            log.warning("could not load sync ledger %s", self._path)

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self._path)

    def is_synced(self, segment_id: str) -> bool:
        return segment_id in self._data.get("segments", {})

    def mark_synced(self, segment_id: str, *, size_bytes: int, dest: str) -> None:
        segs = self._data.setdefault("segments", {})
        segs[segment_id] = {"size_bytes": size_bytes, "dest": dest}
        self._data["dest_fingerprint"] = dest
        self._save()

    def mark_many_synced(self, entries: dict[str, int], dest: str) -> None:
        for sid, size in entries.items():
            self.mark_synced(sid, size_bytes=size, dest=dest)

    def remove(self, segment_id: str) -> None:
        segs = self._data.get("segments", {})
        if segment_id in segs:
            del segs[segment_id]
            self._save()

    def remove_many(self, segment_ids: list[str]) -> None:
        segs = self._data.get("segments", {})
        changed = False
        for sid in segment_ids:
            if sid in segs:
                del segs[sid]
                changed = True
        if changed:
            self._save()

    def synced_ids(self) -> set[str]:
        return set(self._data.get("segments", {}).keys())

    def apply_refresh(self, already_on_dest: set[str], dest: str) -> set[str]:
        """Mark segments present on destination (dry-run) as synced."""
        segs = self._data.setdefault("segments", {})
        for sid in already_on_dest:
            if sid not in segs:
                segs[sid] = {"size_bytes": 0, "dest": dest, "source": "dry_run"}
        self._data["dest_fingerprint"] = dest
        self._save()
        return self.synced_ids()


class SegmentStore:
    def __init__(self, root: Path, ledger: SyncLedger | None = None) -> None:
        self.root = root
        self.ledger = ledger or SyncLedger()

    def list_segments(
        self,
        synced_filter: Literal["all", "yes", "no"] = "all",
    ) -> dict[str, Any]:
        days: dict[str, list[dict[str, Any]]] = {}
        if not self.root.is_dir():
            return {"output_dir": str(self.root), "days": []}

        day_dirs = sorted(
            (p for p in self.root.iterdir() if p.is_dir()),
            key=lambda p: p.name,
            reverse=True,
        )
        for day_dir in day_dirs:
            day = day_dir.name
            seg_rows: list[dict[str, Any]] = []
            stamp_dirs = sorted(
                (p for p in day_dir.iterdir() if p.is_dir()),
                key=lambda p: p.name,
                reverse=True,
            )
            for stamp_dir in stamp_dirs:
                segment_id = f"{day}/{stamp_dir.name}"
                if not SEGMENT_ID_RE.match(segment_id):
                    continue
                info = self._segment_info(segment_id, day_dir, stamp_dir)
                if synced_filter == "yes" and not info.synced:
                    continue
                if synced_filter == "no" and info.synced:
                    continue
                seg_rows.append(_info_to_dict(info))
            if seg_rows:
                days[day] = seg_rows

        day_list = [{"day": d, "segments": segs} for d, segs in days.items()]
        return {"output_dir": str(self.root), "days": day_list}

    def _segment_info(self, segment_id: str, day_dir: Path, stamp_dir: Path) -> SegmentInfo:
        recording = is_recording(stamp_dir)
        duration, clean = _read_segment_meta(stamp_dir)
        video = stamp_dir / "video.mp4"
        has_video = video.is_file() and video.stat().st_size > 0
        thumb = stamp_dir / THUMB_NAME
        files = sorted(
            f.name for f in stamp_dir.iterdir() if f.is_file() and f.name in ALLOWED_FILES
        )
        return SegmentInfo(
            id=segment_id,
            day=day_dir.name,
            stamp=stamp_dir.name,
            size_bytes=_dir_size(stamp_dir),
            duration_s=duration,
            clean=clean,
            recording=recording,
            synced=self.ledger.is_synced(segment_id),
            has_video=has_video,
            has_thumb=thumb.is_file(),
            files=files,
        )

    def assert_mutable(self, segment_id: str) -> Path:
        seg_dir = resolve_segment_dir(self.root, segment_id)
        if is_recording(seg_dir):
            raise RecordingLockedError(f"segment is still recording: {segment_id}")
        return seg_dir

    def delete_segments(self, segment_ids: list[str]) -> int:
        removed = 0
        for sid in segment_ids:
            seg_dir = self.assert_mutable(sid)
            shutil.rmtree(seg_dir)
            self.ledger.remove(sid)
            removed += 1
        return removed

    def resolve_file(self, segment_id: str, name: str) -> Path:
        if name not in ALLOWED_FILES:
            raise PathEscapeError(f"file not allowed: {name}")
        seg_dir = resolve_segment_dir(self.root, segment_id)
        target = (seg_dir / name).resolve()
        if not str(target).startswith(str(seg_dir.resolve()) + os.sep):
            raise PathEscapeError("file path escape")
        if not target.is_file():
            raise FileNotFoundError(name)
        return target

    def thumb_path(self, segment_id: str) -> Path | None:
        """Return path to thumb.jpg, generating if needed. None if no video."""
        try:
            seg_dir = resolve_segment_dir(self.root, segment_id)
        except (PathEscapeError, FileNotFoundError):
            return None
        if is_recording(seg_dir):
            return None
        video = seg_dir / "video.mp4"
        if not video.is_file() or video.stat().st_size == 0:
            return None
        thumb = seg_dir / THUMB_NAME
        if thumb.is_file():
            return thumb
        if _generate_thumbnail(video, thumb):
            return thumb if thumb.is_file() else None
        return None


def _info_to_dict(info: SegmentInfo) -> dict[str, Any]:
    return {
        "id": info.id,
        "size_bytes": info.size_bytes,
        "duration_s": info.duration_s,
        "clean": info.clean,
        "recording": info.recording,
        "synced": info.synced,
        "has_video": info.has_video,
        "thumb": f"/api/files/{info.id}/thumb" if info.has_video and not info.recording else None,
        "files": info.files,
    }


def _generate_thumbnail(video_path: Path, out_path: Path) -> bool:
    try:
        import cv2
    except ImportError:
        log.debug("opencv not available for thumbnail")
        return False
    try:
        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            return False
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        target_frame = int(fps)  # ~1 s
        cap.set(cv2.CAP_PROP_POS_FRAMES, target_frame)
        ok, frame = cap.read()
        if not ok:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = cap.read()
        cap.release()
        if not ok or frame is None:
            return False
        h, w = frame.shape[:2]
        if w > THUMB_WIDTH:
            nh = int(h * THUMB_WIDTH / w)
            frame = cv2.resize(frame, (THUMB_WIDTH, nh))
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
        if not ok:
            return False
        out_path.write_bytes(buf.tobytes())
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("thumbnail failed for %s: %s", video_path, exc)
        return False


def build_segments_tar(root: Path, segment_ids: list[str], store: SegmentStore) -> Path:
    """Create uncompressed tar of segment dirs; caller deletes when done."""
    for sid in segment_ids:
        store.assert_mutable(sid)
    fd, tmp_name = tempfile.mkstemp(suffix=".tar")
    os.close(fd)
    out = Path(tmp_name)
    with tarfile.open(out, mode="w") as tar:
        for sid in segment_ids:
            seg_dir = resolve_segment_dir(root, sid)
            tar.add(seg_dir, arcname=sid)
    return out