"""Speed-gated recording trigger with hysteresis and force modes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from recorder.config import RecorderConfig


class RecorderMode(str, Enum):
    AUTO = "auto"
    FORCE_ON = "force_on"
    FORCE_OFF = "force_off"


@dataclass
class TriggerState:
    """Public snapshot for API / logging."""

    recording: bool
    mode: RecorderMode
    speed_kmh: float | None
    speed_mph: float | None
    reason: str


class SpeedGate:
    """
    Pure state machine: given speed and mode, decide whether to record.

    Hysteresis: start when speed >= start_kmh for start_hold_s; stop when
    speed < stop_kmh for stop_hold_s while recording. Between stop and start
    thresholds, recording continues if already active.
    """

    def __init__(self, config: RecorderConfig) -> None:
        self._config = config
        self._mode = RecorderMode.AUTO
        self._recording = False
        self._above_start_since: float | None = None
        self._below_stop_since: float | None = None
        self._can_missing_since: float | None = None
        self._last_reason = "idle"

    @property
    def mode(self) -> RecorderMode:
        return self._mode

    @mode.setter
    def mode(self, value: RecorderMode | str) -> None:
        if isinstance(value, str):
            value = RecorderMode(value)
        self._mode = value

    @property
    def recording(self) -> bool:
        return self._recording

    def update_config(self, config: RecorderConfig) -> None:
        self._config = config

    def step(self, speed_kmh: float | None, now: float) -> bool:
        if self._mode == RecorderMode.FORCE_ON:
            self._recording = True
            self._last_reason = "force_on"
            self._reset_timers()
            return True
        if self._mode == RecorderMode.FORCE_OFF:
            self._recording = False
            self._last_reason = "force_off"
            self._reset_timers()
            return False

        start_kmh = self._config.start_kmh()
        stop_kmh = self._config.stop_kmh()

        if speed_kmh is None:
            if self._recording:
                if self._can_missing_since is None:
                    self._can_missing_since = now
                elapsed = now - self._can_missing_since
                if elapsed >= self._config.can_loss_grace_s:
                    self._recording = False
                    self._last_reason = "can_loss"
                    self._reset_timers()
                    return False
                self._last_reason = "can_loss_grace"
                return True
            self._last_reason = "no_speed"
            self._reset_timers()
            return False

        self._can_missing_since = None

        if not self._recording:
            if speed_kmh >= start_kmh:
                if self._above_start_since is None:
                    self._above_start_since = now
                if now - self._above_start_since >= self._config.start_hold_s:
                    self._recording = True
                    self._below_stop_since = None
                    self._last_reason = "started"
            else:
                self._above_start_since = None
                self._last_reason = "below_start"
        else:
            if speed_kmh < stop_kmh:
                if self._below_stop_since is None:
                    self._below_stop_since = now
                if now - self._below_stop_since >= self._config.stop_hold_s:
                    self._recording = False
                    self._above_start_since = None
                    self._last_reason = "stopped"
            else:
                self._below_stop_since = None
                self._last_reason = "recording"

        return self._recording

    def snapshot(self, speed_kmh: float | None) -> TriggerState:
        mph = None if speed_kmh is None else speed_kmh / 1.609344
        return TriggerState(
            recording=self._recording,
            mode=self._mode,
            speed_kmh=speed_kmh,
            speed_mph=mph,
            reason=self._last_reason,
        )

    def _reset_timers(self) -> None:
        self._above_start_since = None
        self._below_stop_since = None
        self._can_missing_since = None