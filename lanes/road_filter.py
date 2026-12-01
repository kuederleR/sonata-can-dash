"""Temporal smoothing of ego lane polylines (overlay state)."""

from __future__ import annotations

import numpy as np

from lanes.schema import BevLaneMeasurement, TrackStatus


class BevLaneKalman:
    """
    Keeps last good paint polylines. On LOCKED, adopts measurement points
    almost directly (light EMA) so overlays stay on detected paint.
    """

    def __init__(self, dt: float = 1.0 / 30.0, max_coast_s: float = 0.45):
        self.dt = float(dt)
        self.max_coast_frames = max(1, int(round(max_coast_s / self.dt)))
        self.initialized = False
        self.lost_frames = 0
        self.confidence = 0.0
        self.last_inliers = 0
        self.last_rms_px = 0.0
        self.last_width_px = 0.0
        self._img_h = 360.0
        self.left_pts = np.zeros((0, 2), dtype=np.float64)
        self.right_pts = np.zeros((0, 2), dtype=np.float64)
        self.left_abc = (0.0, 0.0, 0.0)
        self.right_abc = (0.0, 0.0, 0.0)

    def set_dt(self, dt: float) -> None:
        self.dt = float(dt)
        self.max_coast_frames = max(1, int(round(0.45 / self.dt)))

    def set_image_height(self, img_h: float) -> None:
        self._img_h = float(img_h)

    def update(self, meas: BevLaneMeasurement | None) -> TrackStatus:
        if meas is None or meas.confidence < 0.12:
            self.lost_frames += 1
            self.confidence *= 0.9
            if not self.initialized:
                return "LOST"
            if self.lost_frames > self.max_coast_frames:
                self.confidence = min(self.confidence, 0.15)
                return "LOST"
            return "COASTING"

        new_l = np.asarray(meas.left_pts, dtype=np.float64)
        new_r = np.asarray(meas.right_pts, dtype=np.float64)
        if len(new_l) < 3 or len(new_r) < 3:
            self.lost_frames += 1
            return "COASTING" if self.initialized else "LOST"

        if not self.initialized:
            self.left_pts = new_l.copy()
            self.right_pts = new_r.copy()
            self.left_abc = meas.left_abc
            self.right_abc = meas.right_abc
            self.initialized = True
            self.lost_frames = 0
            self.confidence = meas.confidence
            self.last_inliers = meas.inlier_count
            self.last_rms_px = meas.residual_rms_px
            self.last_width_px = meas.width_px
            return "LOCKED"

        # Gate on near-bottom lateral jump only
        def near_u(pts: np.ndarray) -> float:
            order = np.argsort(pts[:, 1])  # ascending v
            tail = pts[order[-min(4, len(pts)) :]]
            return float(np.mean(tail[:, 0]))

        du = abs(near_u(new_l) - near_u(self.left_pts)) + abs(
            near_u(new_r) - near_u(self.right_pts)
        )
        if du > 100.0:
            self.lost_frames += 1
            self.confidence *= 0.92
            if self.lost_frames > self.max_coast_frames:
                return "LOST"
            return "COASTING"

        # Adopt current paint hits directly. Blending across mismatched v-ranges
        # created fake vertical segments via np.interp edge extrapolation.
        self.left_pts = new_l.copy()
        self.right_pts = new_r.copy()
        self.left_abc = meas.left_abc
        self.right_abc = meas.right_abc

        self.lost_frames = 0
        self.confidence = 0.3 * self.confidence + 0.7 * meas.confidence
        self.last_inliers = meas.inlier_count
        self.last_rms_px = meas.residual_rms_px
        self.last_width_px = meas.width_px
        return "LOCKED"
