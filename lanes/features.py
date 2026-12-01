"""Image-space lane features from paint+contrast mask centroids."""

from __future__ import annotations

import cv2
import numpy as np


def _ego_roi_mask(h: int, w: int, horizon_y: float) -> np.ndarray:
    # Stay well below horizon/overpasses; ego funnel only
    v0 = int(max(horizon_y + 20.0, 0.52 * h))
    v1 = int(min(h - 8, 0.84 * h))
    cx = 0.5 * w
    top_half = 0.12 * w
    bot_half = 0.28 * w
    pts = np.array(
        [
            [cx - top_half, v0],
            [cx + top_half, v0],
            [cx + bot_half, v1],
            [cx - bot_half, v1],
        ],
        dtype=np.int32,
    )
    mask = np.zeros((h, w), dtype=np.uint8)
    cv2.fillConvexPoly(mask, pts, 255)
    hood_v0 = int(0.86 * h)
    mask[hood_v0:, int(0.35 * w) : int(0.65 * w)] = 0
    return mask


def build_lane_candidate_mask(frame_bgr: np.ndarray) -> np.ndarray:
    """White/yellow + local contrast — the cue that lights up real paint."""
    hsv = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HSV)
    hls = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HLS)
    l = hls[:, :, 1].astype(np.float32)

    white = cv2.inRange(hls, (0, 125, 0), (255, 255, 95))
    yellow = cv2.inRange(hsv, (10, 25, 90), (45, 255, 255))
    chroma = cv2.bitwise_or(white, yellow)

    blur = cv2.blur(l, (31, 3))
    contrast = ((l - blur) > 14).astype(np.uint8) * 255
    paint = cv2.bitwise_and(chroma, contrast)
    paint = cv2.morphologyEx(paint, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    paint = cv2.morphologyEx(paint, cv2.MORPH_CLOSE, np.ones((3, 7), np.uint8))
    return paint


def extract_image_peaks(
    frame_bgr: np.ndarray,
    *,
    src_pts: np.ndarray | None = None,
    horizon_y: float | None = None,
    row_stride: int = 2,
    min_sep_px: int = 12,
    max_peaks_per_row: int = 2,
) -> tuple[np.ndarray, np.ndarray]:
    """
    Per-row outermost ON pixels of the paint mask in the ego ROI.

    Left side → leftmost paint column; right side → rightmost paint column.
    """
    del src_pts, min_sep_px, max_peaks_per_row
    h, w = frame_bgr.shape[:2]
    if horizon_y is None:
        horizon_y = 0.45 * h

    paint = build_lane_candidate_mask(frame_bgr)
    roi = _ego_roi_mask(h, w, float(horizon_y))
    paint = cv2.bitwise_and(paint, roi)

    v0 = int(max(horizon_y + 20.0, 0.52 * h))
    v1 = int(min(h - 8, 0.84 * h))
    cx = int(0.5 * w)

    us: list[float] = []
    vs: list[float] = []

    for v in range(v0, v1, row_stride):
        row = paint[v]
        # Ego left boundary = paint in left half closest to center (rightmost left)
        left_idx = np.where(row[: cx - 2] > 0)[0]
        if left_idx.size > 0:
            i1 = int(left_idx.max())
            i0 = i1
            while i0 > 0 and row[i0]:
                i0 -= 1
            us.append(0.5 * (i0 + 1 + i1))
            vs.append(float(v))
        # Ego right boundary = paint in right half closest to center (leftmost right)
        right_idx = np.where(row[cx + 2 :] > 0)[0]
        if right_idx.size > 0:
            i0 = int(right_idx.min()) + cx + 2
            i1 = i0
            while i1 < w and row[i1]:
                i1 += 1
            us.append(0.5 * (i0 + i1 - 1))
            vs.append(float(v))

    if not us:
        return np.zeros(0, dtype=np.float32), np.zeros(0, dtype=np.float32)
    return np.asarray(us, dtype=np.float32), np.asarray(vs, dtype=np.float32)


def build_paint_mask(frame_bgr: np.ndarray) -> np.ndarray:
    h, w = frame_bgr.shape[:2]
    return cv2.bitwise_and(
        build_lane_candidate_mask(frame_bgr), _ego_roi_mask(h, w, 0.45 * h)
    )


def extract_ridge_response_image(frame_bgr: np.ndarray) -> np.ndarray:
    return build_paint_mask(frame_bgr).astype(np.float32)


def extract_bev_peaks(bev_bgr: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    return extract_image_peaks(bev_bgr)
