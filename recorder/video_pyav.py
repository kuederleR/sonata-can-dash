"""OpenCV capture + PyAV software H.264 (dev / Mac / no NVENC)."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Callable

from recorder.config import RecorderConfig

log = logging.getLogger(__name__)


class PyAvVideoRecorder:
    def __init__(self, config: RecorderConfig) -> None:
        self._config = config
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._running = False
        self._last_error: str | None = None
        self._on_frame: Callable[[int, int, int], None] | None = None
        self._output_path: Path | None = None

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
        self._output_path = output_path
        self._on_frame = on_frame
        self._stop.clear()
        self._last_error = None
        self._thread = threading.Thread(target=self._run, name="video-pyav", daemon=True)
        self._thread.start()
        self._running = True

    def stop(self) -> None:
        if not self._running:
            return
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=30.0)
            self._thread = None
        self._running = False

    def _run(self) -> None:
        import cv2

        try:
            import av
        except ImportError as exc:
            self._last_error = f"PyAV not installed: {exc}"
            log.error(self._last_error)
            self._running = False
            return

        cfg = self._config
        cap = cv2.VideoCapture(cfg.camera_device)
        if not cap.isOpened():
            self._last_error = f"cannot open camera {cfg.camera_device}"
            log.error(self._last_error)
            self._running = False
            return

        cap.set(cv2.CAP_PROP_FRAME_WIDTH, cfg.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, cfg.height)
        cap.set(cv2.CAP_PROP_FPS, cfg.fps)

        out_path = self._output_path
        assert out_path is not None
        out_path.parent.mkdir(parents=True, exist_ok=True)

        frame_period = 1.0 / float(cfg.fps)
        frame_index = 0
        pts_ns = 0
        pts_step = int(1e9 / cfg.fps)

        container = av.open(
            str(out_path),
            mode="w",
            format="mp4",
            options={
                "movflags": "frag_keyframe+empty_moov+default_base_moof",
                "frag_duration": "1000000",
            },
        )
        stream = container.add_stream("libx264", rate=cfg.fps)
        stream.width = cfg.width
        stream.height = cfg.height
        stream.pix_fmt = "yuv420p"
        stream.bit_rate = cfg.video_bitrate_bps
        stream.options = {"preset": "veryfast", "tune": "zerolatency"}

        next_deadline = time.monotonic()
        try:
            while not self._stop.is_set():
                now = time.monotonic()
                if now < next_deadline:
                    time.sleep(min(0.005, next_deadline - now))
                    continue
                next_deadline += frame_period

                ok, bgr = cap.read()
                t_mono = time.monotonic_ns()
                if not ok:
                    time.sleep(0.01)
                    continue

                if bgr.shape[1] != cfg.width or bgr.shape[0] != cfg.height:
                    bgr = cv2.resize(bgr, (cfg.width, cfg.height))

                rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
                frame.pts = frame_index
                for packet in stream.encode(frame):
                    packet.pts = frame_index
                    packet.dts = frame_index
                    container.mux(packet)

                if self._on_frame is not None:
                    self._on_frame(frame_index, pts_ns, t_mono)

                frame_index += 1
                pts_ns += pts_step

            for packet in stream.encode():
                container.mux(packet)
            container.close()
        except Exception as exc:  # noqa: BLE001
            self._last_error = str(exc)
            log.exception("PyAV recorder error")
        finally:
            cap.release()
            self._running = False