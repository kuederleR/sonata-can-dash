"""Recording segment directories: metadata, CAN JSONL, frame index."""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

from recorder.config import RecorderConfig

log = logging.getLogger(__name__)

RECORDING_MARKER = "RECORDING"


def disk_free_gb(path: Path) -> float:
    target = path if path.is_dir() else path.parent
    if not target.exists():
        target = target.parent
    usage = shutil.disk_usage(target)
    return usage.free / (1024**3)


def recover_interrupted_segments(output_dir: Path) -> int:
    """Close segments left open after power loss. Returns count repaired."""
    if not output_dir.is_dir():
        return 0
    count = 0
    for marker in output_dir.rglob(RECORDING_MARKER):
        seg_dir = marker.parent
        try:
            _finalize_segment_dir(seg_dir, clean=False, end_reason="interrupted")
            marker.unlink(missing_ok=True)
            count += 1
            log.warning("Recovered interrupted segment: %s", seg_dir)
        except OSError as exc:
            log.error("Failed to recover %s: %s", seg_dir, exc)
    return count


def _finalize_segment_dir(seg_dir: Path, *, clean: bool, end_reason: str) -> None:
    meta_path = seg_dir / "segment.json"
    meta: dict[str, Any] = {}
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = {}
    meta["clean"] = clean
    meta["end_reason"] = end_reason
    meta["ended_wall_ns"] = time.time_ns()
    meta["ended_mono_ns"] = time.monotonic_ns()
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")


class Segment:
    """One recording segment on disk."""

    def __init__(self, directory: Path, config: RecorderConfig) -> None:
        self.directory = directory
        self.config = config
        self._can_f: TextIO | None = None
        self._frames_f: TextIO | None = None
        self._can_lines = 0
        self._frame_lines = 0
        self._last_jsonl_flush = 0.0
        self._last_meta_flush = 0.0
        self._opened_mono = time.monotonic_ns()
        self._opened_wall = time.time_ns()

    @classmethod
    def create(cls, output_dir: Path, config: RecorderConfig) -> Segment:
        now = datetime.now(timezone.utc)
        day = now.strftime("%Y-%m-%d")
        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        directory = output_dir / day / stamp
        directory.mkdir(parents=True, exist_ok=False)
        seg = cls(directory, config)
        seg._write_marker()
        seg._open_writers()
        seg._write_initial_meta()
        return seg

    @property
    def video_path(self) -> Path:
        return self.directory / "video.mp4"

    def _write_marker(self) -> None:
        (self.directory / RECORDING_MARKER).write_text("", encoding="utf-8")

    def _open_writers(self) -> None:
        self._can_f = open(self.directory / "can.jsonl", "a", encoding="utf-8", buffering=1)
        self._frames_f = open(self.directory / "frames.jsonl", "a", encoding="utf-8", buffering=1)
        self._last_jsonl_flush = time.monotonic()
        self._last_meta_flush = time.monotonic()

    def _write_initial_meta(self) -> None:
        meta = {
            "version": 1,
            "clean": False,
            "started_wall_ns": self._opened_wall,
            "started_mono_ns": self._opened_mono,
            "camera_device": self.config.camera_device,
            "width": self.config.width,
            "height": self.config.height,
            "fps": self.config.fps,
            "video_bitrate_bps": self.config.video_bitrate_bps,
            "start_mph": self.config.start_mph,
            "stop_mph": self.config.stop_mph,
            "can_sample_hz": self.config.can_sample_hz,
        }
        self._write_meta(meta)

    def _write_meta(self, meta: dict[str, Any]) -> None:
        path = self.directory / "segment.json"
        path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    def append_can(self, vehicle: dict[str, Any]) -> None:
        if self._can_f is None:
            return
        row = {
            "t_mono_ns": time.monotonic_ns(),
            "t_wall_ns": time.time_ns(),
            "vehicle": vehicle,
        }
        self._can_f.write(json.dumps(row, separators=(",", ":")) + "\n")
        self._can_lines += 1

    def append_frame_index(self, frame_index: int, pts_ns: int, t_mono_ns: int) -> None:
        if self._frames_f is None:
            return
        row = {
            "frame_index": frame_index,
            "pts_ns": pts_ns,
            "t_mono_ns": t_mono_ns,
        }
        self._frames_f.write(json.dumps(row, separators=(",", ":")) + "\n")
        self._frame_lines += 1

    def maybe_flush(self, now: float | None = None) -> None:
        mono = now if now is not None else time.monotonic()
        if mono - self._last_jsonl_flush >= self.config.jsonl_flush_s:
            self.flush_jsonl()
            self._last_jsonl_flush = mono
        if mono - self._last_meta_flush >= self.config.segment_json_flush_s:
            self._refresh_meta()
            self._last_meta_flush = mono

    def flush_jsonl(self) -> None:
        for handle in (self._can_f, self._frames_f):
            if handle is not None:
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass

    def _refresh_meta(self) -> None:
        meta_path = self.directory / "segment.json"
        meta: dict[str, Any] = {}
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                meta = {}
        meta["can_lines"] = self._can_lines
        meta["frame_lines"] = self._frame_lines
        meta["duration_s"] = (time.monotonic_ns() - self._opened_mono) / 1e9
        self._write_meta(meta)

    def close(self, *, clean: bool, end_reason: str = "stopped") -> None:
        self.flush_jsonl()
        _finalize_segment_dir(self.directory, clean=clean, end_reason=end_reason)
        marker = self.directory / RECORDING_MARKER
        marker.unlink(missing_ok=True)
        if self._can_f is not None:
            self._can_f.close()
            self._can_f = None
        if self._frames_f is not None:
            self._frames_f.close()
            self._frames_f = None