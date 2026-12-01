"""Jetson GStreamer pipeline: v4l2src → nvv4l2h264enc → fragmented MP4."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Callable

from recorder.config import RecorderConfig

log = logging.getLogger(__name__)


def gst_available() -> bool:
    try:
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst  # noqa: F401

        return True
    except (ImportError, ValueError):
        return False


class GstVideoRecorder:
    def __init__(self, config: RecorderConfig) -> None:
        self._config = config
        self._running = False
        self._last_error: str | None = None
        self._stop_evt = threading.Event()
        self._pipeline = None
        self._main_loop = None
        self._thread: threading.Thread | None = None
        self._on_frame: Callable[[int, int, int], None] | None = None
        self._frame_index = 0
        self._pts0: int | None = None
        self._mono0: int | None = None
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._running

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def start(
        self,
        output_path: Path,
        on_frame: Callable[[int, int, int], None] | None = None,
    ) -> None:
        if self._running:
            raise RuntimeError("video recorder already running")
        if not gst_available():
            self._last_error = "GStreamer GI bindings unavailable"
            raise RuntimeError(self._last_error)

        self._on_frame = on_frame
        self._frame_index = 0
        self._pts0 = None
        self._mono0 = None
        self._stop_evt = threading.Event()

        self._thread = threading.Thread(
            target=self._run,
            args=(output_path,),
            name="video-gst",
            daemon=True,
        )
        self._thread.start()
        self._running = True

    def stop(self) -> None:
        if not self._running:
            return
        self._stop_evt.set()
        if self._pipeline is not None:
            self._pipeline.send_event(self._import_gst().Event.new_eos())
        if self._thread is not None:
            self._thread.join(timeout=30.0)
            self._thread = None
        self._running = False

    def _import_gst(self):
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        return Gst

    def _run(self, output_path: Path) -> None:
        Gst = self._import_gst()
        Gst.init(None)

        cfg = self._config
        device = cfg.camera_device
        w, h, fps = cfg.width, cfg.height, cfg.fps
        bitrate = cfg.video_bitrate_bps

        # MJPEG UVC path: decode on CPU, encode on NVENC. Raw YUYV uses nvvidconv when available.
        pipeline_str = (
            f"v4l2src device={device} do-timestamp=true ! "
            f"video/x-raw,width={w},height={h},framerate={fps}/1 ! "
            f"videoconvert ! video/x-raw,format=I420 ! "
            f"x264enc bitrate={bitrate // 1000} tune=zerolatency speed-preset=veryfast ! "
            f"h264parse config-interval=1 ! "
            f'mp4mux fragment-duration=1000 streamable=true ! '
            f'filesink location="{output_path}"'
        )

        # Prefer hardware encoder when element exists
        if Gst.ElementFactory.find("nvv4l2h264enc") is not None:
            pipeline_str = (
                f"v4l2src device={device} do-timestamp=true ! "
                f"video/x-raw,width={w},height={h},framerate={fps}/1 ! "
                f"videoconvert ! video/x-raw,format=I420 ! "
                f"nvv4l2h264enc bitrate={bitrate} iframeinterval={fps} ! "
                f"h264parse config-interval=1 ! "
                f'mp4mux fragment-duration=1000 streamable=true ! '
                f'filesink location="{output_path}"'
            )

        try:
            pipeline = Gst.parse_launch(pipeline_str)
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"pipeline parse failed: {exc}"
            log.error(self._last_error)
            self._running = False
            return

        self._pipeline = pipeline
        bus = pipeline.get_bus()

        enc = pipeline.get_by_name("nvv4l2h264enc0")
        if enc is None:
            for el in pipeline.iterate_elements() or []:
                name = el.get_name()
                if "h264enc" in name or el.get_factory().get_name().endswith("h264enc"):
                    enc = el
                    break

        # Probe after h264parse for encoded buffers (PTS in ns)
        h264parse = None
        it = pipeline.iterate_elements()
        if it:
            for el in it:
                if el.get_factory().get_name() == "h264parse":
                    h264parse = el
                    break
        if h264parse is not None:
            sinkpad = h264parse.get_static_pad("sink")
            if sinkpad is not None:
                sinkpad.add_probe(
                    Gst.PadProbeType.BUFFER,
                    self._buffer_probe,
                )

        pipeline.set_state(Gst.State.PLAYING)

        while not self._stop_evt.is_set():
            msg = bus.timed_pop_filtered(
                100 * Gst.MSECOND,
                Gst.MessageType.ERROR | Gst.MessageType.EOS,
            )
            if msg is None:
                continue
            if msg.type == Gst.MessageType.ERROR:
                err, _ = msg.parse_error()
                self._last_error = str(err)
                log.error("GStreamer error: %s", err)
                break
            if msg.type == Gst.MessageType.EOS:
                break

        pipeline.set_state(Gst.State.NULL)
        self._pipeline = None
        self._running = False

    def _buffer_probe(self, pad, info):  # noqa: ANN001
        Gst = self._import_gst()
        buf = info.get_buffer()
        if buf is None:
            return Gst.PadProbeReturn.OK
        pts = buf.pts
        if pts == Gst.CLOCK_TIME_NONE:
            return Gst.PadProbeReturn.OK
        t_mono = time.monotonic_ns()
        with self._lock:
            if self._pts0 is None:
                self._pts0 = pts
                self._mono0 = t_mono
            rel_pts = pts - self._pts0
            rel_mono = self._mono0 + rel_pts  # type: ignore[operator]
            idx = self._frame_index
            self._frame_index += 1
        if self._on_frame is not None:
            try:
                self._on_frame(idx, int(rel_pts), int(rel_mono))
            except Exception:  # noqa: BLE001
                log.exception("on_frame callback failed")
        return Gst.PadProbeReturn.OK