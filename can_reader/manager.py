"""Runtime CAN source: live SocketCAN or optional web-started simulator."""

from __future__ import annotations

import logging
import threading
from typing import Union

from can_reader.decode import FrameDecoder
from can_reader.reader import CanReader, FrameSourceReader
from can_reader.state import SharedState

log = logging.getLogger(__name__)

Reader = Union[CanReader, FrameSourceReader]


def _health_has_can_data(health: dict) -> bool:
    if health.get("interface") == "simulator":
        return True
    fps = float(health.get("frames_per_sec") or 0.0)
    if fps >= 0.5:
        return True
    age = health.get("last_frame_age_s")
    if age is not None and float(age) < 2.0 and fps > 0:
        return True
    return False


class ReaderManager:
    """Owns the active reader thread; can swap to simulator when the bus is silent."""

    def __init__(
        self,
        state: SharedState,
        decoder: FrameDecoder,
        *,
        channel: str,
        interface: str,
        bitrate: int,
        boot_simulate: bool = False,
    ) -> None:
        self._state = state
        self._decoder = decoder
        self._channel = channel
        self._interface = interface
        self._bitrate = bitrate
        self._boot_simulate = boot_simulate
        self._simulating = boot_simulate
        self._lock = threading.Lock()
        self._reader: Reader

        if boot_simulate:
            self._reader = self._make_simulator()
        else:
            self._reader = CanReader(
                state,
                channel=channel,
                interface=interface,
                bitrate=bitrate,
                decoder=decoder,
            )

    def start(self) -> None:
        self._reader.start()

    def stop(self) -> None:
        self._reader.stop()

    def _make_simulator(self) -> FrameSourceReader:
        from can_reader.simulator import Simulator

        sim = Simulator()
        return FrameSourceReader(
            self._state,
            source=sim.next_frame,
            interface_label="simulator",
            decoder=self._decoder,
        )

    def ui_status(self) -> dict:
        snap = self._state.snapshot()
        health = snap.get("health") or {}
        simulating = self._simulating or health.get("interface") == "simulator"
        can_offer = (
            not self._boot_simulate
            and not self._simulating
            and not _health_has_can_data(health)
        )
        return {
            "simulating": simulating,
            "can_offer_simulate": can_offer,
        }

    def start_simulate(self) -> dict:
        if self._boot_simulate:
            raise ValueError("process started with --simulate")
        if self._simulating:
            raise ValueError("simulator already running")
        snap = self._state.snapshot()
        if _health_has_can_data(snap.get("health") or {}):
            raise ValueError("live CAN data present; simulator not allowed")

        with self._lock:
            log.info("Switching CAN source to simulator (no bus data)")
            self._reader.stop()
            self._reader = self._make_simulator()
            self._reader.start()
            self._simulating = True
        return self.ui_status()