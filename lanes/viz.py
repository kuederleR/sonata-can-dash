"""Overlay helpers for ego lane tracking."""

from __future__ import annotations

import cv2
import numpy as np

from lanes.schema import EgoLaneResult


def draw_lane_overlay(
    frame_bgr: np.ndarray,
    result: EgoLaneResult,
    *,
    bev: np.ndarray | None = None,
    points_xy: tuple[np.ndarray, np.ndarray] | None = None,
    geom=None,
) -> np.ndarray:
    out = frame_bgr.copy()
    color_l = _certainty_color(None if result.left is None else result.left.confidence)
    color_r = _certainty_color(None if result.right is None else result.right.confidence)

    # Draw raw peaks lightly for debug
    if points_xy is not None:
        us, vs = points_xy
        for ui, vi in zip(us.astype(int), vs.astype(int)):
            if 0 <= ui < out.shape[1] and 0 <= vi < out.shape[0]:
                cv2.circle(out, (int(ui), int(vi)), 1, (40, 40, 40), -1)

    if result.left and result.right and len(result.left.points_2d) >= 2 and len(result.right.points_2d) >= 2:
        left_pts = np.asarray(result.left.points_2d, dtype=np.float32)
        right_pts = np.asarray(result.right.points_2d, dtype=np.float32)
        ribbon = np.vstack([left_pts, right_pts[::-1]]).astype(np.int32)
        fill = out.copy()
        pair = 0.5 * (
            (0.0 if result.left is None else result.left.confidence)
            + (0.0 if result.right is None else result.right.confidence)
        )
        cv2.fillPoly(fill, [ribbon], _certainty_color(pair, fill=True))
        cv2.addWeighted(fill, 0.28, out, 0.72, 0, out)

    if result.left and len(result.left.points_2d) >= 2:
        pts = np.asarray(result.left.points_2d, dtype=np.int32).reshape(-1, 1, 2)
        cv2.polylines(out, [pts], False, color_l, 3, cv2.LINE_AA)
    if result.right and len(result.right.points_2d) >= 2:
        pts = np.asarray(result.right.points_2d, dtype=np.int32).reshape(-1, 1, 2)
        cv2.polylines(out, [pts], False, color_r, 3, cv2.LINE_AA)

    status_color = {
        "LOCKED": (60, 220, 60),
        "COASTING": (40, 200, 255),
        "LOST": (60, 60, 220),
    }.get(result.status, (200, 200, 200))

    if _metrics_plausible(result):
        metric_lines = [
            f"d0={result.d0_m:+.2f}m  W={result.lane_width_m:.2f}m",
            f"th={np.degrees(result.theta_rad):+.1f}deg  R={_radius_str(result.kappa_1pm)}",
        ]
    else:
        metric_lines = ["meters need a saved homography"]
    left_c = result.left.confidence if result.left is not None else 0.0
    right_c = result.right.confidence if result.right is not None else 0.0
    lines = [
        f"{result.status}  L={left_c:.2f}  R={right_c:.2f}",
        *metric_lines,
        f"pts={result.inlier_count}  {result.frame_ms:.1f}ms",
    ]
    y = 22
    for text in lines:
        cv2.putText(out, text, (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(out, text, (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, status_color, 1, cv2.LINE_AA)
        y += 20

    if bev is not None:
        inset = _bev_inset(bev, result)
        ih, iw = inset.shape[:2]
        h, w = out.shape[:2]
        scale = min(0.32 * w / iw, 0.42 * h / ih)
        nw, nh = max(1, int(iw * scale)), max(1, int(ih * scale))
        small = cv2.resize(inset, (nw, nh), interpolation=cv2.INTER_AREA)
        x0, y0 = w - nw - 8, h - nh - 8
        out[y0 : y0 + nh, x0 : x0 + nw] = small
        cv2.rectangle(out, (x0, y0), (x0 + nw - 1, y0 + nh - 1), (220, 220, 220), 1)

    return out


def _certainty_color(confidence: float | None, *, fill: bool = False) -> tuple[int, int, int]:
    """Electric blue when a line is steady, gray when it is jiggling."""
    electric = np.array([255, 120, 20] if not fill else [170, 80, 16], dtype=np.float64)
    gray = np.array([150, 150, 150] if not fill else [90, 90, 90], dtype=np.float64)
    c = 0.0 if confidence is None else float(np.clip(confidence, 0.0, 1.0))
    return tuple(int(round(v)) for v in gray * (1.0 - c) + electric * c)


def _metrics_plausible(result: EgoLaneResult) -> bool:
    if result.left is None or result.right is None:
        return False
    return bool(
        2.2 <= result.lane_width_m <= 5.5
        and abs(result.d0_m) < 2.5
        and abs(result.theta_rad) < 0.6
        and np.isfinite(result.kappa_1pm)
        and abs(result.kappa_1pm) < 0.05
    )


def _radius_str(kappa: float) -> str:
    if abs(kappa) < 1e-5:
        return "inf"
    return f"{1.0 / kappa:+.0f}m"


def _bev_inset(bev: np.ndarray, result: EgoLaneResult) -> np.ndarray:
    vis = bev.copy()
    for boundary in (result.left, result.right):
        if boundary is None or not boundary.points_bev:
            continue
        poly = np.asarray(boundary.points_bev, dtype=np.int32).reshape(-1, 1, 2)
        cv2.polylines(vis, [poly], False, _certainty_color(boundary.confidence), 2, cv2.LINE_AA)
    cx = int(vis.shape[1] / 2)
    cy = vis.shape[0] - 12
    cv2.drawMarker(vis, (cx, cy), (0, 0, 255), cv2.MARKER_TRIANGLE_UP, 12, 2)
    return vis
