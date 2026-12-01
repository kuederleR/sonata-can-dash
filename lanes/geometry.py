"""Camera / BEV homography: load/save, warp, pixel↔metric ground."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np

DEFAULT_IMAGE_SIZE = (640, 360)
DEFAULT_BEV_SIZE = (400, 600)
# (x_min, x_max, y_min, y_max) meters — X right, Y forward
DEFAULT_BEV_BOUNDS = (-10.0, 10.0, 3.0, 60.0)


@dataclass
class CameraCalibration:
    image_size: tuple[int, int]
    src_pts: np.ndarray  # (4, 2) float32 image trapezoid TL, TR, BR, BL
    dst_pts: np.ndarray  # (4, 2) float32 BEV rectangle TL, TR, BR, BL
    bev_size: tuple[int, int]
    bev_metric_bounds: tuple[float, float, float, float]
    H: np.ndarray  # image → BEV
    H_inv: np.ndarray  # BEV → image
    camera_height_m: float = 1.0
    vanishing_point: tuple[float, float] | None = None
    horizon_y: float | None = None
    standard_lane_width_prior_m: float = 3.70
    extras: dict[str, Any] | None = None

    @property
    def img_w(self) -> int:
        return int(self.image_size[0])

    @property
    def img_h(self) -> int:
        return int(self.image_size[1])

    @property
    def bev_w(self) -> int:
        return int(self.bev_size[0])

    @property
    def bev_h(self) -> int:
        return int(self.bev_size[1])

    @property
    def x_min_m(self) -> float:
        return float(self.bev_metric_bounds[0])

    @property
    def x_max_m(self) -> float:
        return float(self.bev_metric_bounds[1])

    @property
    def y_min_m(self) -> float:
        return float(self.bev_metric_bounds[2])

    @property
    def y_max_m(self) -> float:
        return float(self.bev_metric_bounds[3])

    @property
    def sx(self) -> float:
        """Meters per BEV pixel (lateral)."""
        return (self.x_max_m - self.x_min_m) / float(self.bev_w)

    @property
    def sy(self) -> float:
        """Meters per BEV pixel (longitudinal)."""
        return (self.y_max_m - self.y_min_m) / float(self.bev_h)


def _default_src_pts(
    image_size: tuple[int, int],
    vanishing_x: float,
    horizon_y: float,
) -> np.ndarray:
    img_w, img_h = image_size
    top_y = horizon_y + 8.0
    top_half_w = 38.0
    return np.float32(
        [
            [vanishing_x - top_half_w, top_y],
            [vanishing_x + top_half_w, top_y],
            [img_w * 0.92, img_h - 5.0],
            [img_w * 0.08, img_h - 5.0],
        ]
    )


def _default_dst_pts(bev_size: tuple[int, int]) -> np.ndarray:
    bev_w, bev_h = bev_size
    # Lane-ish corridor centered in BEV (~3.7 m wide at default metric scale)
    left = bev_w * 0.34
    right = bev_w * 0.66
    return np.float32(
        [
            [left, 20.0],
            [right, 20.0],
            [right, bev_h - 20.0],
            [left, bev_h - 20.0],
        ]
    )


def compute_homography(src_pts: np.ndarray, dst_pts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    src = np.asarray(src_pts, dtype=np.float32).reshape(4, 2)
    dst = np.asarray(dst_pts, dtype=np.float32).reshape(4, 2)
    H = cv2.getPerspectiveTransform(src, dst)
    H_inv = cv2.getPerspectiveTransform(dst, src)
    return H, H_inv


def calibration_from_points(
    image_size: tuple[int, int],
    src_pts: np.ndarray,
    dst_pts: np.ndarray,
    bev_size: tuple[int, int] = DEFAULT_BEV_SIZE,
    bev_metric_bounds: tuple[float, float, float, float] = DEFAULT_BEV_BOUNDS,
    camera_height_m: float = 1.0,
    vanishing_point: tuple[float, float] | None = None,
    horizon_y: float | None = None,
    standard_lane_width_prior_m: float = 3.70,
    extras: dict[str, Any] | None = None,
) -> CameraCalibration:
    H, H_inv = compute_homography(src_pts, dst_pts)
    return CameraCalibration(
        image_size=(int(image_size[0]), int(image_size[1])),
        src_pts=np.asarray(src_pts, dtype=np.float32).reshape(4, 2),
        dst_pts=np.asarray(dst_pts, dtype=np.float32).reshape(4, 2),
        bev_size=(int(bev_size[0]), int(bev_size[1])),
        bev_metric_bounds=tuple(float(v) for v in bev_metric_bounds),  # type: ignore[arg-type]
        H=H,
        H_inv=H_inv,
        camera_height_m=float(camera_height_m),
        vanishing_point=vanishing_point,
        horizon_y=horizon_y,
        standard_lane_width_prior_m=float(standard_lane_width_prior_m),
        extras=extras,
    )


def seed_to_calibration(seed: dict[str, Any]) -> CameraCalibration:
    """Build a workable CameraCalibration from the adas-style seed JSON."""
    img_w, img_h = seed.get("image_size", list(DEFAULT_IMAGE_SIZE))
    image_size = (int(img_w), int(img_h))
    vp = seed.get("vanishing_point", [image_size[0] / 2.0, image_size[1] * 0.5])
    horizon_y = float(seed.get("horizon_y", vp[1]))
    vanishing_x = float(vp[0])

    if "src_pts" in seed and "dst_pts" in seed:
        src_pts = np.asarray(seed["src_pts"], dtype=np.float32)
        dst_pts = np.asarray(seed["dst_pts"], dtype=np.float32)
    else:
        src_pts = _default_src_pts(image_size, vanishing_x, horizon_y)
        bev_size = tuple(seed.get("bev_size", list(DEFAULT_BEV_SIZE)))
        dst_pts = _default_dst_pts((int(bev_size[0]), int(bev_size[1])))

    bev_size = tuple(seed.get("bev_size", list(DEFAULT_BEV_SIZE)))
    bounds = tuple(seed.get("bev_metric_bounds", list(DEFAULT_BEV_BOUNDS)))

    known = {
        "image_size",
        "src_pts",
        "dst_pts",
        "bev_size",
        "bev_metric_bounds",
        "H",
        "H_inv",
        "camera_height_m",
        "vanishing_point",
        "horizon_y",
        "standard_lane_width_prior_m",
    }
    extras = {k: v for k, v in seed.items() if k not in known}

    return calibration_from_points(
        image_size=image_size,
        src_pts=src_pts,
        dst_pts=dst_pts,
        bev_size=(int(bev_size[0]), int(bev_size[1])),
        bev_metric_bounds=(float(bounds[0]), float(bounds[1]), float(bounds[2]), float(bounds[3])),
        camera_height_m=float(seed.get("camera_height_m", 1.0)),
        vanishing_point=(float(vp[0]), float(vp[1])),
        horizon_y=horizon_y,
        standard_lane_width_prior_m=float(
            seed.get("standard_lane_width_prior_m", seed.get("lane_width_prior_m", 3.70))
        ),
        extras=extras or None,
    )


def load_calibration(path: str | Path) -> CameraCalibration:
    path = Path(path)
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)

    if "src_pts" in data and "dst_pts" in data:
        H = np.asarray(data["H"], dtype=np.float64) if "H" in data else None
        H_inv = np.asarray(data["H_inv"], dtype=np.float64) if "H_inv" in data else None
        src_pts = np.asarray(data["src_pts"], dtype=np.float32)
        dst_pts = np.asarray(data["dst_pts"], dtype=np.float32)
        if H is None or H_inv is None:
            H, H_inv = compute_homography(src_pts, dst_pts)
        img_w, img_h = data.get("image_size", list(DEFAULT_IMAGE_SIZE))
        bev_w, bev_h = data.get("bev_size", list(DEFAULT_BEV_SIZE))
        bounds = data.get("bev_metric_bounds", list(DEFAULT_BEV_BOUNDS))
        vp = data.get("vanishing_point")
        known = {
            "image_size",
            "src_pts",
            "dst_pts",
            "bev_size",
            "bev_metric_bounds",
            "H",
            "H_inv",
            "camera_height_m",
            "vanishing_point",
            "horizon_y",
            "standard_lane_width_prior_m",
        }
        extras = {k: v for k, v in data.items() if k not in known}
        return CameraCalibration(
            image_size=(int(img_w), int(img_h)),
            src_pts=src_pts.reshape(4, 2),
            dst_pts=dst_pts.reshape(4, 2),
            bev_size=(int(bev_w), int(bev_h)),
            bev_metric_bounds=(float(bounds[0]), float(bounds[1]), float(bounds[2]), float(bounds[3])),
            H=np.asarray(H, dtype=np.float64),
            H_inv=np.asarray(H_inv, dtype=np.float64),
            camera_height_m=float(data.get("camera_height_m", 1.0)),
            vanishing_point=(float(vp[0]), float(vp[1])) if vp else None,
            horizon_y=float(data["horizon_y"]) if data.get("horizon_y") is not None else None,
            standard_lane_width_prior_m=float(data.get("standard_lane_width_prior_m", 3.70)),
            extras=extras or None,
        )

    return seed_to_calibration(data)


def calibration_to_dict(calib: CameraCalibration) -> dict[str, Any]:
    out: dict[str, Any] = {
        "image_size": [calib.img_w, calib.img_h],
        "src_pts": calib.src_pts.astype(float).tolist(),
        "dst_pts": calib.dst_pts.astype(float).tolist(),
        "bev_size": [calib.bev_w, calib.bev_h],
        "bev_metric_bounds": list(calib.bev_metric_bounds),
        "H": calib.H.astype(float).tolist(),
        "H_inv": calib.H_inv.astype(float).tolist(),
        "camera_height_m": calib.camera_height_m,
        "standard_lane_width_prior_m": calib.standard_lane_width_prior_m,
    }
    if calib.vanishing_point is not None:
        out["vanishing_point"] = list(calib.vanishing_point)
    if calib.horizon_y is not None:
        out["horizon_y"] = calib.horizon_y
    if calib.extras:
        out.update(calib.extras)
    return out


def save_calibration(calib: CameraCalibration, path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(calibration_to_dict(calib), f, indent=2)
        f.write("\n")


def ensure_default_calibration(
    active_path: str | Path,
    seed_path: str | Path,
) -> CameraCalibration:
    """Load active calib, or materialize one from seed if missing."""
    active_path = Path(active_path)
    if active_path.is_file():
        return load_calibration(active_path)
    calib = load_calibration(seed_path)
    save_calibration(calib, active_path)
    return calib


class CameraGeometry:
    """Runtime geometry helper wrapping a CameraCalibration."""

    def __init__(self, calib: CameraCalibration):
        self.calib = calib

    def warp_to_bev(self, frame: np.ndarray) -> np.ndarray:
        return cv2.warpPerspective(
            frame,
            self.calib.H,
            (self.calib.bev_w, self.calib.bev_h),
            flags=cv2.INTER_LINEAR,
        )

    def warp_from_bev(self, bev: np.ndarray, out_size: tuple[int, int] | None = None) -> np.ndarray:
        w, h = out_size or (self.calib.img_w, self.calib.img_h)
        return cv2.warpPerspective(bev, self.calib.H_inv, (w, h), flags=cv2.INTER_LINEAR)

    def bev_px_to_ground(self, u: np.ndarray, v: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """BEV pixel → ground meters (X lateral right, Y forward)."""
        x = self.calib.x_min_m + (np.asarray(u, dtype=np.float64) + 0.5) * self.calib.sx
        # Image row 0 is far (y_max); row bev_h-1 is near (y_min)
        y = self.calib.y_max_m - (np.asarray(v, dtype=np.float64) + 0.5) * self.calib.sy
        return x.astype(np.float32), y.astype(np.float32)

    def ground_to_bev_px(self, x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        u = (np.asarray(x, dtype=np.float64) - self.calib.x_min_m) / self.calib.sx - 0.5
        v = (self.calib.y_max_m - np.asarray(y, dtype=np.float64)) / self.calib.sy - 0.5
        return u.astype(np.float32), v.astype(np.float32)

    def ground_to_image(
        self, x: np.ndarray, y: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray]:
        u_bev, v_bev = self.ground_to_bev_px(x, y)
        pts = np.stack([u_bev, v_bev], axis=-1).reshape(-1, 1, 2).astype(np.float32)
        out = cv2.perspectiveTransform(pts, self.calib.H_inv).reshape(-1, 2)
        return out[:, 0].astype(np.float32), out[:, 1].astype(np.float32)

    def image_to_ground(
        self, u: np.ndarray, v: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray]:
        pts = np.stack([u, v], axis=-1).reshape(-1, 1, 2).astype(np.float32)
        out = cv2.perspectiveTransform(pts, self.calib.H).reshape(-1, 2)
        return self.bev_px_to_ground(out[:, 0], out[:, 1])
