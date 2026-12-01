"""Pick GStreamer (Jetson) or PyAV fallback."""

from __future__ import annotations

import logging
import os

from recorder.config import RecorderConfig
from recorder.video_gst import GstVideoRecorder, gst_available
from recorder.video_null import NullVideoRecorder
from recorder.video_pyav import PyAvVideoRecorder

log = logging.getLogger(__name__)


def create_video_recorder(
    config: RecorderConfig,
    force_pyav: bool = False,
    *,
    allow_null: bool = False,
):
    prefer = os.environ.get("SONATA_VIDEO_BACKEND", "").lower()
    if allow_null and prefer in ("", "null"):
        log.info("Using null video backend (CAN-only)")
        return NullVideoRecorder()
    if force_pyav or prefer == "pyav":
        log.info("Using PyAV video backend")
        return PyAvVideoRecorder(config)
    if prefer == "gst":
        if gst_available():
            log.info("Using GStreamer video backend (forced)")
            return GstVideoRecorder(config)
        log.warning("GStreamer requested but unavailable; falling back to PyAV")
        return PyAvVideoRecorder(config)
    if gst_available():
        try:
            import platform

            machine = platform.machine().lower()
            if machine in ("aarch64", "arm64"):
                log.info("Using GStreamer video backend")
                return GstVideoRecorder(config)
        except Exception:  # noqa: BLE001
            pass
    log.info("Using PyAV video backend")
    return PyAvVideoRecorder(config)