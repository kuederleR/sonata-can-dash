"""No-op video backend (CAN-only segments)."""

from __future__ import annotations

from pathlib import Path
from typing import Callable


class NullVideoRecorder:
    def __init__(self) -> None:
        self._running = False
        self._last_error: str | None = None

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
        output_path.touch()
        self._running = True

    def stop(self) -> None:
        self._running = False