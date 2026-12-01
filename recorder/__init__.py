"""Driving data recorder: speed-gated UVC video + decoded CAN segments."""

from recorder.config import RecorderConfig, default_config_path, load_config, save_config

__all__ = [
    "RecorderConfig",
    "default_config_path",
    "load_config",
    "save_config",
]


def __getattr__(name: str):
    if name == "RecorderController":
        from recorder.controller import RecorderController

        return RecorderController
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")