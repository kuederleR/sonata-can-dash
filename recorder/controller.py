"""Background recorder thread: speed gate + segment + video lifecycle."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from can_reader.state import SharedState
from recorder.config import RecorderConfig, apply_config_patch, load_config, save_config
from recorder.session import Segment, disk_free_gb, recover_interrupted_segments
from recorder.trigger import RecorderMode, SpeedGate
from recorder.video_factory import create_video_recorder

log = logging.getLogger(__name__)


@dataclass
class RecorderStatus:
    gate_recording: bool = False
    mode: str = "auto"
    speed_kmh: float | None = None
    speed_mph: float | None = None
    gate_reason: str = "idle"
    segment_path: str | None = None
    segment_elapsed_s: float | None = None
    camera_active: bool = False
    disk_free_gb: float | None = None
    output_dir: str = ""
    config: dict[str, Any] = field(default_factory=dict)
    config_load_error: str | None = None
    last_error: str | None = None
    recovered_segments: int = 0


class RecorderController:
    def __init__(
        self,
        vehicle_state: SharedState,
        *,
        config_path: Path | None = None,
        force_pyav: bool = False,
        allow_null_video: bool = False,
    ) -> None:
        self._vehicle_state = vehicle_state
        self._config_path = config_path
        self._force_pyav = force_pyav
        self._allow_null_video = allow_null_video
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        self._cfg, self._cfg_err = load_config(config_path)
        self._gate = SpeedGate(self._cfg)
        self._segment: Segment | None = None
        self._video = create_video_recorder(
            self._cfg,
            force_pyav=force_pyav,
            allow_null=allow_null_video,
        )
        self._segment_started_mono: float | None = None
        self._last_can_sample = 0.0
        self._last_error: str | None = self._cfg_err
        self._recovered = 0
        self._recovered_done = False

        out = self._cfg.resolved_output_dir()
        if out == Path.cwd() / "recordings" and not Path("/mnt/ssd/sonata/recordings").is_dir():
            log.warning(
                "SSD mount /mnt/ssd/sonata/recordings not found; using %s",
                out,
            )

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="recorder", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=35.0)
            self._thread = None
        self._end_segment(clean=True, reason="shutdown")

    def set_mode(self, mode: str) -> None:
        with self._lock:
            self._gate.mode = RecorderMode(mode)

    def get_mode(self) -> str:
        return self._gate.mode.value

    def get_config(self) -> RecorderConfig:
        with self._lock:
            return self._cfg

    def patch_config(self, patch: dict[str, Any]) -> RecorderConfig:
        with self._lock:
            merged = apply_config_patch(self._cfg, patch)
            errs = merged.validate()
            if errs:
                raise ValueError("; ".join(errs))
            save_config(merged, self._config_path)
            self._cfg = merged
            self._gate.update_config(merged)
            self._video = create_video_recorder(
                merged,
                force_pyav=self._force_pyav,
                allow_null=self._allow_null_video,
            )
            return merged

    def status(self) -> RecorderStatus:
        snap = self._vehicle_state.snapshot()
        speed = snap["vehicle"].get("speed_kmh")
        with self._lock:
            trig = self._gate.snapshot(speed)
            cfg = self._cfg
            seg = self._segment
            elapsed = None
            seg_path = None
            if seg is not None and self._segment_started_mono is not None:
                elapsed = time.monotonic() - self._segment_started_mono
                seg_path = str(seg.directory)
            out_dir = cfg.resolved_output_dir()
            try:
                free = disk_free_gb(out_dir)
            except OSError:
                free = None
            return RecorderStatus(
                gate_recording=trig.recording,
                mode=trig.mode.value,
                speed_kmh=trig.speed_kmh,
                speed_mph=trig.speed_mph,
                gate_reason=trig.reason,
                segment_path=seg_path,
                segment_elapsed_s=elapsed,
                camera_active=self._video.running,
                disk_free_gb=free,
                output_dir=str(out_dir),
                config=cfg.to_dict(),
                config_load_error=self._cfg_err,
                last_error=self._last_error,
                recovered_segments=self._recovered,
            )

    def status_dict(self) -> dict[str, Any]:
        return asdict(self.status())

    def _run(self) -> None:
        tick = 0.05
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                self._last_error = str(exc)
                log.exception("recorder tick failed")
            time.sleep(tick)

    def _tick(self) -> None:
        if not self._recovered_done:
            out = self._cfg.resolved_output_dir()
            self._recovered = recover_interrupted_segments(out)
            self._recovered_done = True

        snap = self._vehicle_state.snapshot()
        speed = snap["vehicle"].get("speed_kmh")
        now = time.monotonic()

        with self._lock:
            want = self._gate.step(speed, now)
            cfg = self._cfg

        if want and self._segment is None:
            if not self._can_start_segment(cfg):
                return
            self._begin_segment(cfg)
        elif not want and self._segment is not None:
            self._end_segment(clean=True, reason="gate")
        elif want and self._segment is not None:
            self._maybe_rotate(cfg, now)
            self._sample_can(snap["vehicle"], now, cfg)
            self._segment.maybe_flush(now)

    def _can_start_segment(self, cfg: RecorderConfig) -> bool:
        out = cfg.resolved_output_dir()
        try:
            out.mkdir(parents=True, exist_ok=True)
            free = disk_free_gb(out)
        except OSError as exc:
            self._last_error = f"output dir unavailable: {exc}"
            return False
        if free < cfg.min_free_gb:
            self._last_error = f"disk free {free:.1f} GB below min {cfg.min_free_gb} GB"
            return False
        return True

    def _begin_segment(self, cfg: RecorderConfig) -> None:
        try:
            seg = Segment.create(cfg.resolved_output_dir(), cfg)
        except OSError as exc:
            self._last_error = f"segment create failed: {exc}"
            log.error(self._last_error)
            return

        def on_frame(index: int, pts_ns: int, t_mono_ns: int) -> None:
            if self._segment is seg:
                seg.append_frame_index(index, pts_ns, t_mono_ns)

        try:
            self._video.start(seg.video_path, on_frame=on_frame)
        except Exception as exc:  # noqa: BLE001
            if self._allow_null_video:
                log.warning("video start failed (%s); using CAN-only segment", exc)
                from recorder.video_null import NullVideoRecorder

                self._video = NullVideoRecorder()
                self._video.start(seg.video_path, on_frame=None)
            else:
                self._last_error = f"video start failed: {exc}"
                log.error(self._last_error)
                seg.close(clean=False, end_reason="video_start_failed")
                return

        if self._video.last_error and not self._allow_null_video:
            self._last_error = self._video.last_error
            seg.close(clean=False, end_reason="video_start_failed")
            return

        self._segment = seg
        self._segment_started_mono = time.monotonic()
        self._last_can_sample = 0.0
        self._last_error = None
        log.info("Recording segment %s", seg.directory)

    def _end_segment(self, *, clean: bool, reason: str) -> None:
        if self._video.running:
            self._video.stop()
        seg = self._segment
        self._segment = None
        self._segment_started_mono = None
        if seg is None:
            return
        if self._video.last_error:
            self._last_error = self._video.last_error
            clean = False
            reason = "video_error"
        seg.close(clean=clean, end_reason=reason)
        log.info("Closed segment %s (clean=%s)", seg.directory, clean)

    def _maybe_rotate(self, cfg: RecorderConfig, now: float) -> None:
        if self._segment_started_mono is None:
            return
        if now - self._segment_started_mono < cfg.max_segment_s:
            return
        log.info("Rotating segment after %.0f s", cfg.max_segment_s)
        self._end_segment(clean=True, reason="rotate")
        if self._can_start_segment(cfg):
            with self._lock:
                still = self._gate.recording
            if still:
                self._begin_segment(cfg)

    def _sample_can(self, vehicle: dict[str, Any], now: float, cfg: RecorderConfig) -> None:
        if self._segment is None:
            return
        period = 1.0 / cfg.can_sample_hz
        if now - self._last_can_sample < period:
            return
        self._last_can_sample = now
        self._segment.append_can(vehicle)