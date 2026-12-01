"""Persistent recorder configuration (survives reboot)."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

KMH_PER_MPH = 1.609344


def default_output_dir() -> Path:
    """Where segments are stored when output_dir is unset in config."""
    env = os.environ.get("SONATA_RECORDINGS_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    legacy = Path("/mnt/ssd/sonata/recordings")
    if legacy.is_dir():
        return legacy
    return Path.home() / "sonata" / "recordings"


def default_config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    if base:
        root = Path(base)
    else:
        root = Path.home() / ".config"
    return root / "sonata-recorder" / "config.json"


@dataclass
class RecorderConfig:
    start_mph: float = 45.0
    stop_mph: float = 35.0
    start_hold_s: float = 0.5
    stop_hold_s: float = 3.0
    can_loss_grace_s: float = 5.0
    camera_device: str = "/dev/video0"
    width: int = 1920
    height: int = 1080
    fps: int = 30
    video_bitrate_bps: int = 8_000_000
    output_dir: str = ""  # empty → default_output_dir() at load
    can_sample_hz: float = 50.0
    max_segment_s: float = 600.0
    min_free_gb: float = 10.0
    segment_json_flush_s: float = 3.0
    jsonl_flush_s: float = 1.0
    sync_host: str = ""
    sync_user: str = ""
    sync_dest: str = "~/sonata-recordings"
    sync_port: int = 22

    def start_kmh(self) -> float:
        return self.start_mph * KMH_PER_MPH

    def stop_kmh(self) -> float:
        return self.stop_mph * KMH_PER_MPH

    def resolved_output_dir(self) -> Path:
        if self.output_dir.strip():
            return Path(self.output_dir).expanduser()
        return default_output_dir()

    def validate(self) -> list[str]:
        errors: list[str] = []
        if self.start_mph <= self.stop_mph:
            errors.append("start_mph must be greater than stop_mph")
        if self.start_mph < 0 or self.stop_mph < 0:
            errors.append("speed thresholds must be non-negative")
        if self.start_hold_s < 0 or self.stop_hold_s < 0:
            errors.append("hold times must be non-negative")
        if self.can_loss_grace_s < 0:
            errors.append("can_loss_grace_s must be non-negative")
        if self.width < 1 or self.height < 1 or self.fps < 1:
            errors.append("invalid video geometry or fps")
        if self.video_bitrate_bps < 100_000:
            errors.append("video_bitrate_bps too low")
        if self.can_sample_hz < 1 or self.can_sample_hz > 200:
            errors.append("can_sample_hz out of range (1–200)")
        if self.max_segment_s < 10:
            errors.append("max_segment_s must be at least 10")
        if self.min_free_gb < 0:
            errors.append("min_free_gb must be non-negative")
        if self.sync_port < 1 or self.sync_port > 65535:
            errors.append("sync_port out of range")
        return errors

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        if not d.get("output_dir"):
            d["output_dir"] = str(default_output_dir())
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RecorderConfig:
        known = {f.name for f in fields(cls)}
        filtered = {k: v for k, v in data.items() if k in known}
        cfg = cls(**filtered)
        if not str(filtered.get("output_dir", "")).strip():
            cfg.output_dir = ""
        return cfg


def load_config(path: Path | None = None) -> tuple[RecorderConfig, str | None]:
    """Load config; returns (config, error_message_if_fallback)."""
    p = path or default_config_path()
    if not p.is_file():
        return RecorderConfig(), None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("config root must be an object")
        cfg = RecorderConfig.from_dict(raw)
        errs = cfg.validate()
        if errs:
            return RecorderConfig(), f"invalid config {p}: {'; '.join(errs)}"
        return cfg, None
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        return RecorderConfig(), f"could not load {p}: {exc}"


def save_config(cfg: RecorderConfig, path: Path | None = None) -> None:
    errs = cfg.validate()
    if errs:
        raise ValueError("; ".join(errs))
    p = path or default_config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = cfg.to_dict()
    if payload.get("output_dir") == str(default_output_dir()):
        # Store empty to re-resolve SSD mount on each boot
        payload["output_dir"] = ""
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
            f.write("\n")
        shutil.move(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def apply_config_patch(cfg: RecorderConfig, patch: dict[str, Any]) -> RecorderConfig:
    """Merge API patch into a copy of cfg."""
    d = asdict(cfg)
    known = set(d.keys())
    for key, value in patch.items():
        if key in known:
            d[key] = value
    merged = RecorderConfig.from_dict(d)
    return merged