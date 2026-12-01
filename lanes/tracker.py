"""Ego lane tracking.

Each edge follows its own lane points, so both sides can sit on the paint.
A jump onto a different lane is ignored. Each edge also carries a certainty
that falls when that line jiggles. Homography is only for meters.
"""

from __future__ import annotations

import time
from pathlib import Path

import cv2
import numpy as np

from lanes.geometry import CameraCalibration, CameraGeometry, load_calibration
from lanes.schema import EgoLaneResult, LaneBoundary, TrackStatus
from lanes.ufld import UfldDetector

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_WEIGHTS = ROOT / "lanes" / "models" / "culane_res18.pth"


class EgoLaneTracker:
    def __init__(
        self,
        calib: CameraCalibration | str | Path,
        *,
        working_size: tuple[int, int] = (1280, 720),
        fps: float = 30.0,
        rng_seed: int = 0,
        weights: str | Path | None = None,
        device: str | None = None,
    ):
        del rng_seed  # kept so older call sites stay valid
        if isinstance(calib, (str, Path)):
            calib = load_calibration(calib)
        self.calib = calib
        self.geom = CameraGeometry(calib)
        self.working_size = working_size
        self.fps = fps
        self.detector = UfldDetector(weights or DEFAULT_WEIGHTS, device=device)
        self._road = _RoadRibbon()
        self._last_rms_px = 0.0
        self._last_inliers = 0

    def reset(self) -> None:
        self._road = _RoadRibbon()
        self._last_rms_px = 0.0
        self._last_inliers = 0

    def process(self, frame_bgr: np.ndarray) -> EgoLaneResult:
        t0 = time.perf_counter()
        w, h = self.working_size
        if frame_bgr.shape[1] != w or frame_bgr.shape[0] != h:
            frame = cv2.resize(frame_bgr, (w, h), interpolation=cv2.INTER_AREA)
        else:
            frame = frame_bgr

        lanes = self.detector.detect(frame)
        left_meas, right_meas = _select_ego(
            lanes, w, h, self._road.left_coef, self._road.right_coef
        )
        left_pts, right_pts, left_fresh, right_fresh = self._road.update(
            left_meas, right_meas, h
        )
        self._last_rms_px = self._road.resid_px

        left = self._pack_side("left", left_pts, self._road.left_conf) if left_pts is not None else None
        right = self._pack_side("right", right_pts, self._road.right_conf) if right_pts is not None else None
        status = _status(left, right, left_fresh, right_fresh)
        d0, theta, kappa, width_m, rms_m = self._derive_metric(left, right)

        n_left = 0 if left is None else len(left.points_2d)
        n_right = 0 if right is None else len(right.points_2d)
        self._last_inliers = n_left + n_right
        parts = [b.confidence for b in (left, right) if b is not None]
        conf = float(np.mean(parts)) if parts else 0.0

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return EgoLaneResult(
            status=status,
            confidence=float(np.clip(conf, 0.0, 1.0)),
            d0_m=d0,
            theta_rad=theta,
            kappa_1pm=kappa,
            lane_width_m=width_m,
            left=left,
            right=right,
            inlier_count=self._last_inliers,
            residual_rms_px=self._last_rms_px,
            residual_rms_m=rms_m,
            frame_ms=elapsed_ms,
        )

    def _pack_side(self, side: str, pts: np.ndarray, confidence: float) -> LaneBoundary | None:
        w, h = self.working_size
        pts2: list[list[float]] = []
        for u, v in pts:
            if not np.isfinite(u) or not np.isfinite(v):
                continue
            if 0 <= u < w and 0 <= v < h:
                pts2.append([float(u), float(v)])
        if len(pts2) < 2:
            return None

        pts_bev: list[list[float]] = []
        pts3: list[list[float]] = []
        img_pts = np.asarray(pts2, dtype=np.float32).reshape(-1, 1, 2)
        bev_pts = cv2.perspectiveTransform(img_pts, self.calib.H).reshape(-1, 2)
        x_m, y_m = self.geom.bev_px_to_ground(bev_pts[:, 0], bev_pts[:, 1])
        for (ub, vb), xm, ym in zip(bev_pts, x_m, y_m):
            if not np.isfinite(xm) or not np.isfinite(ym):
                continue
            pts_bev.append([float(ub), float(vb)])
            pts3.append([float(xm), float(ym), 0.0])

        poly_img = _poly_uv(pts2)
        poly3 = [0.0, 0.0, 0.0]
        if len(pts3) >= 4:
            ys = np.asarray([p[1] for p in pts3], dtype=np.float64)
            xs = np.asarray([p[0] for p in pts3], dtype=np.float64)
            A = np.column_stack([ys * ys, ys, np.ones_like(ys)])
            try:
                sol, _, _, _ = np.linalg.lstsq(A, xs, rcond=None)
                poly3 = [float(sol[0]), float(sol[1]), float(sol[2])]
            except np.linalg.LinAlgError:
                pass

        return LaneBoundary(
            side=side,  # type: ignore[arg-type]
            confidence=float(np.clip(confidence, 0.0, 1.0)),
            points_2d=pts2,
            points_bev=pts_bev,
            points_3d=pts3,
            polynomial_bev=poly_img,
            polynomial_3d=poly3,
        )

    def _derive_metric(
        self,
        left: LaneBoundary | None,
        right: LaneBoundary | None,
    ) -> tuple[float, float, float, float, float]:
        if left is None or right is None or not left.points_3d or not right.points_3d:
            return 0.0, 0.0, 0.0, self.calib.standard_lane_width_prior_m, 0.0

        def near_x(boundary: LaneBoundary) -> float:
            pts = sorted(boundary.points_3d, key=lambda p: p[1])
            chunk = pts[: max(3, len(pts) // 4)]
            return float(np.mean([p[0] for p in chunk]))

        xl, xr = near_x(left), near_x(right)
        width = float(abs(xr - xl))
        d0 = 0.5 * (xl + xr)
        if left.polynomial_3d and right.polynomial_3d:
            a = 0.5 * (left.polynomial_3d[0] + right.polynomial_3d[0])
            b = 0.5 * (left.polynomial_3d[1] + right.polynomial_3d[1])
            kappa, theta = 2.0 * a, b
        else:
            kappa, theta = 0.0, 0.0
        rms_m = self._last_rms_px * self.calib.sx
        return float(d0), float(theta), float(kappa), width, float(rms_m)

    @property
    def last_bev(self) -> np.ndarray | None:
        return None

    @property
    def last_points(self) -> tuple[np.ndarray, np.ndarray] | None:
        return None


_V0 = 520.0
_VS = 140.0


class _RoadRibbon:
    """One smoothed curve per edge. A jump onto a different lane is ignored."""

    def __init__(self) -> None:
        self.left_c: np.ndarray | None = None
        self.right_c: np.ndarray | None = None
        self._miss = {"left": 0, "right": 0}
        self._cert = {"left": _LineCertainty(), "right": _LineCertainty()}
        self.left_conf = 0.0
        self.right_conf = 0.0
        self.resid_px = 0.0
        self._img_h = 720

    @property
    def left_coef(self) -> np.ndarray | None:
        return None if self.left_c is None else self.left_c.copy()

    @property
    def right_coef(self) -> np.ndarray | None:
        return None if self.right_c is None else self.right_c.copy()

    def update(
        self,
        left_pts: np.ndarray | None,
        right_pts: np.ndarray | None,
        img_h: int,
    ) -> tuple[np.ndarray | None, np.ndarray | None, bool, bool]:
        self._img_h = img_h
        self.resid_px = 0.0
        left_fit = _robust_curve(left_pts) if left_pts is not None else None
        right_fit = _robust_curve(right_pts) if right_pts is not None else None
        left_fresh = self._follow("left", left_fit)
        right_fresh = self._follow("right", right_fit)
        self.left_conf = self._cert["left"].observe(self.left_c, img_h, left_fresh)
        self.right_conf = self._cert["right"].observe(self.right_c, img_h, right_fresh)
        return (
            self._draw(self.left_c),
            self._draw(self.right_c),
            left_fresh,
            right_fresh,
        )

    def _follow(self, side: str, fit: tuple | None) -> bool:
        current = self.left_c if side == "left" else self.right_c
        if fit is None or not _fit_ok(current, fit):
            self._miss[side] += 1
            if self._miss[side] > 12:
                if side == "left":
                    self.left_c = None
                else:
                    self.right_c = None
            return False
        coef, _vmin, _vmax, resid = fit
        self.resid_px = max(self.resid_px, resid)
        if current is None:
            updated = coef.copy()
        else:
            gain = np.array([0.5, 0.36, 0.2] if resid < 4.0 else [0.28, 0.18, 0.1])
            updated = current + gain * (coef - current)
        if side == "left":
            self.left_c = updated
        else:
            self.right_c = updated
        self._miss[side] = 0
        return True

    def _draw(self, coef: np.ndarray | None) -> np.ndarray | None:
        if coef is None:
            return None
        vs = np.linspace(0.50 * self._img_h, 0.98 * self._img_h, 36)
        return np.stack([_eval_curve(coef, vs), vs], axis=1)


class _LineCertainty:
    """Certainty falls as a line wiggles, and holds up through a smooth move."""

    def __init__(self) -> None:
        self.prev: np.ndarray | None = None
        self.vel: np.ndarray | None = None
        self.jitter = 0.0

    def observe(self, coef: np.ndarray | None, img_h: int, fresh: bool) -> float:
        if coef is None:
            self.prev = None
            self.vel = None
            self.jitter = 0.8 * self.jitter + 0.2 * 16.0
            return _certainty(self.jitter)
        if not fresh:
            self.jitter = 0.9 * self.jitter + 0.1 * 9.0
            return _certainty(self.jitter)
        vs = np.array([0.58, 0.72, 0.86, 0.96]) * img_h
        u = _eval_curve(coef, vs)
        if self.prev is None:
            self.prev = u
            self.vel = np.zeros_like(u)
            return _certainty(self.jitter)
        du = u - self.prev
        assert self.vel is not None
        hf = np.abs(du - self.vel)
        self.vel = 0.72 * self.vel + 0.28 * du
        self.prev = u
        self.jitter = 0.8 * self.jitter + 0.2 * float(np.mean(hf))
        return _certainty(self.jitter)


def _certainty(jitter_px: float) -> float:
    """1 when the line is steady, near 0 once it is shaking by ~12 px."""
    return float(np.clip(np.exp(-jitter_px / 6.5), 0.0, 1.0))


def _fit_ok(current: np.ndarray | None, fit: tuple) -> bool:
    coef, vmin, vmax, resid = fit
    if current is None:
        return resid < 12.0
    gap = _curve_gap(current, coef, vmin, vmax)
    if gap > 110.0:
        return False
    return not (resid > 8.0 and gap > 36.0)


def _select_ego(
    lanes: np.ndarray,
    img_w: int,
    img_h: int,
    prev_left: np.ndarray | None = None,
    prev_right: np.ndarray | None = None,
) -> tuple[np.ndarray | None, np.ndarray | None]:
    """Pick the left and right lanes.

    With no history, take the clean line closest to image center. Once a
    side is locked, keep the candidate that continues that curve so a
    wiggly inner detection cannot steal a far line.
    """
    del img_h
    cx = 0.5 * img_w
    cands: list[tuple[np.ndarray, np.ndarray, float, float, float, float]] = []
    for lane in lanes:
        fit = _robust_curve(lane)
        if fit is None:
            continue
        coef, vmin, vmax, resid = fit
        near_u = float(_eval_curve(coef, np.array([vmax]))[0])
        cands.append((lane, coef, vmin, vmax, resid, near_u))

    def pick(side: str, prev: np.ndarray | None) -> np.ndarray | None:
        if side == "left":
            pool = [c for c in cands if c[5] < cx - 8]
        else:
            pool = [c for c in cands if c[5] > cx + 8]
        if not pool:
            return None
        if prev is not None:
            ranked = sorted(
                pool,
                key=lambda c: _curve_gap(prev, c[1], max(c[2], 360.0), min(c[3], 700.0)),
            )
            gap = _curve_gap(prev, ranked[0][1], max(ranked[0][2], 360.0), min(ranked[0][3], 700.0))
            if gap <= 110.0:
                return ranked[0][0]
            return None
        best_resid = min(c[4] for c in pool)
        clean = [c for c in pool if c[4] <= best_resid + 2.5]
        clean.sort(key=lambda c: abs(c[5] - cx))
        return clean[0][0]

    return pick("left", prev_left), pick("right", prev_right)


def _robust_curve(
    pts: np.ndarray,
) -> tuple[np.ndarray, float, float, float] | None:
    """Quadratic u(v) with a few passes of residual trimming.

    Returns coefficients, v-range of the inliers, and inlier residual std.
    """
    valid = pts[np.isfinite(pts[:, 0])]
    if len(valid) < 5:
        return None
    v = valid[:, 1].astype(np.float64)
    u = valid[:, 0].astype(np.float64)
    keep = np.ones(len(v), dtype=bool)
    coef = None
    for _ in range(3):
        if int(keep.sum()) < 5:
            break
        coef = _fit_curve(v[keep], u[keep])
        resid = u - _eval_curve(coef, v)
        center = np.median(resid[keep])
        mad = np.median(np.abs(resid[keep] - center)) + 1e-3
        keep = np.abs(resid - center) < max(14.0, 2.6 * 1.4826 * mad)
    if coef is None or int(keep.sum()) < 5:
        return None
    span = float(v[keep].max() - v[keep].min()) or 1.0
    near = np.clip((v[keep] - v[keep].min()) / span, 0.0, 1.0)
    weight = 0.35 + 0.65 * near * near
    coef = _fit_curve(v[keep], u[keep], weight)
    resid = u[keep] - _eval_curve(coef, v[keep])
    return coef, float(v[keep].min()), float(v[keep].max()), float(np.std(resid))


def _fit_curve(v: np.ndarray, u: np.ndarray, weight: np.ndarray | None = None) -> np.ndarray:
    t = (v - _V0) / _VS
    A = np.column_stack([np.ones_like(t), t, t * t])
    target = u
    if weight is not None:
        sw = np.sqrt(np.clip(weight, 1e-3, None))
        A = A * sw[:, None]
        target = u * sw
    coef, *_ = np.linalg.lstsq(A, target, rcond=None)
    return coef


def _eval_curve(coef: np.ndarray, v: np.ndarray) -> np.ndarray:
    t = (v - _V0) / _VS
    return coef[0] + coef[1] * t + coef[2] * t * t


def _curve_gap(a: np.ndarray, b: np.ndarray, vmin: float, vmax: float) -> float:
    if vmax - vmin < 30:
        return abs(float(a[0] - b[0]))
    vs = np.linspace(vmin, vmax, 8)
    return float(np.mean(np.abs(_eval_curve(a, vs) - _eval_curve(b, vs))))


def _status(
    left: LaneBoundary | None,
    right: LaneBoundary | None,
    left_fresh: bool,
    right_fresh: bool,
) -> TrackStatus:
    have_l = left is not None
    have_r = right is not None
    if have_l and have_r and left_fresh and right_fresh:
        return "LOCKED"
    if have_l or have_r:
        return "COASTING"
    return "LOST"


def _poly_uv(pts: list[list[float]]) -> list[float]:
    vs = np.asarray([p[1] for p in pts], dtype=np.float64)
    us = np.asarray([p[0] for p in pts], dtype=np.float64)
    if len(pts) < 4:
        return [0.0, 0.0, float(us.mean()) if len(us) else 0.0]
    A = np.column_stack([vs * vs, vs, np.ones_like(vs)])
    try:
        sol, _, _, _ = np.linalg.lstsq(A, us, rcond=None)
        return [float(sol[0]), float(sol[1]), float(sol[2])]
    except np.linalg.LinAlgError:
        return [0.0, 0.0, float(us.mean())]
