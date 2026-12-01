"""Shared video recorder interface."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Protocol


class VideoRecorder(Protocol):
    """Hardware or software H.264 segment writer."""

    def start(self, output_path: Path, on_frame: Callable[[int, int, int], None] | None = None) -> None:
        """Begin writing output_path. on_frame(index, pts_ns, t_mono_ns) optional."""

    def stop(self) -> None:
        ...

    @property
    def running(self) -> bool:
        ...

    @property
    def last_error(self) -> str | None:
        ...