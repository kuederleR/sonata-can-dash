"""Dataclasses and JSON shapes for ego lane tracking."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal


TrackStatus = Literal["LOCKED", "COASTING", "LOST"]


@dataclass
class LaneBoundary:
    side: Literal["left", "right"]
    confidence: float
    points_2d: list[list[float]] = field(default_factory=list)  # image [u, v]
    points_bev: list[list[float]] = field(default_factory=list)
    points_3d: list[list[float]] = field(default_factory=list)
    polynomial_bev: list[float] = field(default_factory=list)  # image u(v)=a v^2+b v+c
    polynomial_3d: list[float] = field(default_factory=list)


@dataclass
class EgoLaneResult:
    status: TrackStatus
    confidence: float
    d0_m: float
    theta_rad: float
    kappa_1pm: float
    lane_width_m: float
    left: LaneBoundary | None = None
    right: LaneBoundary | None = None
    inlier_count: int = 0
    residual_rms_px: float = 0.0
    residual_rms_m: float = 0.0
    frame_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class BevLaneMeasurement:
    """Single-frame ego lane observation in image space."""

    left_abc: tuple[float, float, float]
    right_abc: tuple[float, float, float]
    left_pts: list[list[float]]  # [[u,v], ...] near→far or far→near
    right_pts: list[list[float]]
    inlier_count: int
    residual_rms_px: float
    confidence: float
    width_px: float
