"""Ego-lane association: outermost paint peaks → smoothed polylines."""

from __future__ import annotations

import numpy as np

from lanes.schema import BevLaneMeasurement


def _eval(v: np.ndarray, abc: tuple[float, float, float]) -> np.ndarray:
    a, b, c = abc
    return a * v * v + b * v + c


def _fit_poly(v: np.ndarray, u: np.ndarray) -> tuple[float, float, float] | None:
    if len(v) < 4:
        return None
    w = np.clip((v - v.min() + 5.0) / 50.0, 0.5, 3.0)
    A = np.column_stack([v * v, v, np.ones_like(v)])
    ATA = (A * w[:, None]).T @ (A * w[:, None])
    ATb = (A * w[:, None]).T @ (u * w)
    reg = np.diag([120.0, 0.1, 1e-4])
    try:
        sol = np.linalg.solve(ATA + reg, ATb)
    except np.linalg.LinAlgError:
        return None
    return float(sol[0]), float(sol[1]), float(sol[2])


def _smooth_u(v: np.ndarray, u: np.ndarray, win: int = 5) -> np.ndarray:
    """Moving-average smooth on u ordered by v."""
    if len(u) < 3:
        return u
    order = np.argsort(v)
    uu = u[order].copy()
    half = max(1, win // 2)
    out = uu.copy()
    for i in range(len(uu)):
        a = max(0, i - half)
        b = min(len(uu), i + half + 1)
        out[i] = float(np.mean(uu[a:b]))
    # restore original order mapping
    restored = np.empty_like(u)
    restored[order] = out
    return restored


def _side_polyline(
    u: np.ndarray,
    v: np.ndarray,
    *,
    side: str,
    img_w: int,
    v_min: float,
    v_max: float,
) -> list[list[float]]:
    """
    Build a polyline from peaks on one side.
    Bin by v and keep the outermost peak in each bin.
    """
    cx = 0.5 * img_w
    if side == "L":
        mask = (u < cx - 4) & (v >= v_min) & (v <= v_max)
    else:
        mask = (u > cx + 4) & (v >= v_min) & (v <= v_max)
    if int(np.sum(mask)) < 3:
        return []

    uu = u[mask]
    vv = v[mask]
    # Bin rows (~4px)
    bins = np.round(vv / 4.0).astype(int)
    pts_u: list[float] = []
    pts_v: list[float] = []
    for b in sorted(set(bins.tolist()), reverse=True):  # near→far via later sort
        sel = bins == b
        ub = uu[sel]
        vb = vv[sel]
        # Prefer paint closest to lane center (ego boundaries), not shoulder/barrier
        if side == "L":
            j = int(np.argmax(ub))  # rightmost in left half
        else:
            j = int(np.argmin(ub))  # leftmost in right half
        pts_u.append(float(ub[j]))
        pts_v.append(float(vb[j]))

    if len(pts_u) < 3:
        return []

    pts_u_arr = np.asarray(pts_u, dtype=np.float64)
    pts_v_arr = np.asarray(pts_v, dtype=np.float64)

    # Reject lateral outliers vs a robust linear trend (kills hood glare kinks)
    if len(pts_u_arr) >= 5:
        A = np.column_stack([pts_v_arr, np.ones_like(pts_v_arr)])
        try:
            sol, _, _, _ = np.linalg.lstsq(A, pts_u_arr, rcond=None)
            pred = A @ sol
            resid = np.abs(pts_u_arr - pred)
            keep = resid <= max(10.0, 2.5 * float(np.median(resid)))
            if int(np.sum(keep)) >= 3:
                pts_u_arr = pts_u_arr[keep]
                pts_v_arr = pts_v_arr[keep]
        except np.linalg.LinAlgError:
            pass

    pts_u_arr = _smooth_u(pts_v_arr, pts_u_arr, win=5)
    order = np.argsort(-pts_v_arr)  # bottom→top
    return [[float(pts_u_arr[i]), float(pts_v_arr[i])] for i in order]


def associate_ego_lane_image(
    u: np.ndarray,
    v: np.ndarray,
    *,
    img_w: int,
    img_h: int,
    vanishing_x: float | None = None,
    horizon_y: float | None = None,
    prev_left: tuple[float, float, float] | None = None,
    prev_right: tuple[float, float, float] | None = None,
    inlier_thresh_px: float = 8.0,
    ransac_iters: int = 0,
    min_inliers_per_side: int = 5,
    rng: np.random.Generator | None = None,
) -> BevLaneMeasurement | None:
    """
    Fit ego boundaries by connecting outermost paint peaks on each side.

    This keeps overlays on detected markings (the peaks), instead of a
    sliding-window search that drifts onto asphalt.
    """
    del vanishing_x, prev_left, prev_right, inlier_thresh_px, ransac_iters, rng

    if len(u) < 8:
        return None

    u = np.asarray(u, dtype=np.float64)
    v = np.asarray(v, dtype=np.float64)
    hy = float(horizon_y) if horizon_y is not None else 0.45 * img_h
    cx = 0.5 * img_w
    v_bot = 0.92 * img_h
    v_top = max(hy + 12.0, 0.50 * img_h)
    w_min = 0.14 * img_w
    w_max = 0.55 * img_w

    left_pts = _side_polyline(u, v, side="L", img_w=img_w, v_min=v_top, v_max=v_bot)
    right_pts = _side_polyline(u, v, side="R", img_w=img_w, v_min=v_top, v_max=v_bot)

    # Require real paint on both sides for overlay lock. (One-sided mirror
    # produced convincing-looking but wrong left boundaries on dashed washout.)
    if len(left_pts) < min_inliers_per_side or len(right_pts) < min_inliers_per_side:
        return None

    left_u = np.asarray([p[0] for p in left_pts], dtype=np.float64)
    left_v = np.asarray([p[1] for p in left_pts], dtype=np.float64)
    right_u = np.asarray([p[0] for p in right_pts], dtype=np.float64)
    right_v = np.asarray([p[1] for p in right_pts], dtype=np.float64)

    left = _fit_poly(left_v, left_u)
    right = _fit_poly(right_v, right_u)
    if left is None or right is None:
        return None

    # Width check near bottom
    v_ref = min(float(left_v.max()), float(right_v.max()))
    width = float(_eval(np.array([v_ref]), right)[0] - _eval(np.array([v_ref]), left)[0])
    if width < w_min or width > w_max:
        return None
    if not (
        float(_eval(np.array([v_ref]), left)[0])
        < cx
        < float(_eval(np.array([v_ref]), right)[0])
    ):
        return None

    rms_l = float(np.sqrt(np.mean((left_u - _eval(left_v, left)) ** 2)))
    rms_r = float(np.sqrt(np.mean((right_u - _eval(right_v, right)) ** 2)))
    rms = 0.5 * (rms_l + rms_r)
    n_inl = len(left_pts) + len(right_pts)
    conf = float(np.clip(0.45 * min(1.0, n_inl / 20.0) + 0.4 * np.exp(-rms / 8.0) + 0.2, 0.15, 1.0))

    # Dense smooth samples from the regularized fit (anchored to paint inliers)
    def densify(abc, v_src: np.ndarray) -> list[list[float]]:
        vv = np.linspace(float(v_src.min()), float(v_src.max()), 36)
        uu = _eval(vv, abc)
        order = np.argsort(-vv)
        return [[float(uu[i]), float(vv[i])] for i in order]

    return BevLaneMeasurement(
        left_abc=left,
        right_abc=right,
        left_pts=densify(left, left_v),
        right_pts=densify(right, right_v),
        inlier_count=n_inl,
        residual_rms_px=rms,
        confidence=conf,
        width_px=width,
    )


associate_ego_lane_bev = associate_ego_lane_image
