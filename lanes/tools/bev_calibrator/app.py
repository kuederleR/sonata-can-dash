"""FastAPI app for interactive BEV / homography calibration."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from lanes.geometry import (
    DEFAULT_BEV_BOUNDS,
    DEFAULT_BEV_SIZE,
    CameraGeometry,
    calibration_from_points,
    calibration_to_dict,
    ensure_default_calibration,
    load_calibration,
    save_calibration,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


class CalibPayload(BaseModel):
    image_size: list[int]
    src_pts: list[list[float]]
    dst_pts: list[list[float]]
    bev_size: list[int] = Field(default_factory=lambda: list(DEFAULT_BEV_SIZE))
    bev_metric_bounds: list[float] = Field(default_factory=lambda: list(DEFAULT_BEV_BOUNDS))
    camera_height_m: float = 1.0
    standard_lane_width_prior_m: float = 3.70
    vanishing_point: list[float] | None = None
    horizon_y: float | None = None
    position_frac: float | None = 0.15


class FrameRequest(BaseModel):
    frame_index: int | None = None
    position_frac: float | None = 0.15


def _encode_jpeg(img: np.ndarray, quality: int = 85) -> str:
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError("JPEG encode failed")
    return base64.b64encode(buf.tobytes()).decode("ascii")


def _read_frame(video_path: Path, frame_index: int | None, position_frac: float | None) -> tuple[np.ndarray, int, int]:
    if not video_path.is_file():
        raise HTTPException(status_code=404, detail=f"Video not found: {video_path}")
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise HTTPException(status_code=500, detail="Cannot open video")
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
    if frame_index is not None:
        idx = int(np.clip(frame_index, 0, max(0, total - 1)))
    else:
        frac = 0.15 if position_frac is None else float(position_frac)
        idx = int(np.clip(frac, 0.0, 1.0) * max(0, total - 1))
    cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
    ok, frame = cap.read()
    cap.release()
    if not ok or frame is None:
        raise HTTPException(status_code=500, detail="Failed to read frame")
    return frame, idx, total


def _draw_guides(bev: np.ndarray, calib) -> np.ndarray:
    out = bev.copy()
    h, w = out.shape[:2]
    # Metric grid every 5 m longitudinally, 1 m laterally near ego
    geom = CameraGeometry(calib)
    for x_m in np.arange(calib.x_min_m, calib.x_max_m + 0.01, 1.0):
        u0, v0 = geom.ground_to_bev_px(np.array([x_m]), np.array([calib.y_min_m]))
        u1, v1 = geom.ground_to_bev_px(np.array([x_m]), np.array([calib.y_max_m]))
        color = (60, 60, 60) if abs(x_m) > 0.01 else (80, 80, 200)
        cv2.line(out, (int(u0[0]), int(v0[0])), (int(u1[0]), int(v1[0])), color, 1)
    for y_m in np.arange(calib.y_min_m, calib.y_max_m + 0.01, 5.0):
        u0, v0 = geom.ground_to_bev_px(np.array([calib.x_min_m]), np.array([y_m]))
        u1, v1 = geom.ground_to_bev_px(np.array([calib.x_max_m]), np.array([y_m]))
        cv2.line(out, (int(u0[0]), int(v0[0])), (int(u1[0]), int(v1[0])), (50, 50, 50), 1)

    # Nominal lane width guides at ±W/2
    half = calib.standard_lane_width_prior_m / 2.0
    for x_m in (-half, half):
        u0, v0 = geom.ground_to_bev_px(np.array([x_m]), np.array([calib.y_min_m]))
        u1, v1 = geom.ground_to_bev_px(np.array([x_m]), np.array([calib.y_max_m]))
        cv2.line(out, (int(u0[0]), int(v0[0])), (int(u1[0]), int(v1[0])), (40, 200, 40), 1)

    cv2.putText(out, "BEV", (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (220, 220, 220), 1, cv2.LINE_AA)
    cv2.rectangle(out, (0, 0), (w - 1, h - 1), (180, 180, 180), 1)
    return out


def create_app(
    video_path: Path,
    calib_path: Path,
    seed_path: Path,
) -> FastAPI:
    app = FastAPI(title="BEV Homography Calibrator", docs_url=None, redoc_url=None)
    app.state.video_path = video_path  # type: ignore[attr-defined]
    app.state.calib_path = calib_path  # type: ignore[attr-defined]
    app.state.seed_path = seed_path  # type: ignore[attr-defined]

    # Ensure active calib exists
    ensure_default_calibration(calib_path, seed_path)

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/calib")
    async def get_calib() -> dict[str, Any]:
        calib = load_calibration(calib_path)
        return calibration_to_dict(calib)

    @app.post("/api/calib")
    async def post_calib(payload: CalibPayload) -> dict[str, Any]:
        calib = calibration_from_points(
            image_size=(int(payload.image_size[0]), int(payload.image_size[1])),
            src_pts=np.asarray(payload.src_pts, dtype=np.float32),
            dst_pts=np.asarray(payload.dst_pts, dtype=np.float32),
            bev_size=(int(payload.bev_size[0]), int(payload.bev_size[1])),
            bev_metric_bounds=(
                float(payload.bev_metric_bounds[0]),
                float(payload.bev_metric_bounds[1]),
                float(payload.bev_metric_bounds[2]),
                float(payload.bev_metric_bounds[3]),
            ),
            camera_height_m=payload.camera_height_m,
            vanishing_point=tuple(payload.vanishing_point) if payload.vanishing_point else None,  # type: ignore[arg-type]
            horizon_y=payload.horizon_y,
            standard_lane_width_prior_m=payload.standard_lane_width_prior_m,
        )
        save_calibration(calib, calib_path)
        return {"ok": True, "path": str(calib_path), "calib": calibration_to_dict(calib)}

    @app.post("/api/frame")
    async def api_frame(req: FrameRequest) -> dict[str, Any]:
        frame, idx, total = _read_frame(video_path, req.frame_index, req.position_frac)
        calib = load_calibration(calib_path)
        # Resize to calib working size for consistent point coords
        tw, th = calib.img_w, calib.img_h
        if frame.shape[1] != tw or frame.shape[0] != th:
            frame = cv2.resize(frame, (tw, th), interpolation=cv2.INTER_AREA)
        return {
            "frame_index": idx,
            "total_frames": total,
            "image_size": [tw, th],
            "image_jpeg_b64": _encode_jpeg(frame),
        }

    @app.post("/api/preview")
    async def api_preview(payload: CalibPayload) -> dict[str, Any]:
        frame, idx, total = _read_frame(video_path, None, payload.position_frac)
        calib = calibration_from_points(
            image_size=(int(payload.image_size[0]), int(payload.image_size[1])),
            src_pts=np.asarray(payload.src_pts, dtype=np.float32),
            dst_pts=np.asarray(payload.dst_pts, dtype=np.float32),
            bev_size=(int(payload.bev_size[0]), int(payload.bev_size[1])),
            bev_metric_bounds=(
                float(payload.bev_metric_bounds[0]),
                float(payload.bev_metric_bounds[1]),
                float(payload.bev_metric_bounds[2]),
                float(payload.bev_metric_bounds[3]),
            ),
            camera_height_m=payload.camera_height_m,
            vanishing_point=tuple(payload.vanishing_point) if payload.vanishing_point else None,  # type: ignore[arg-type]
            horizon_y=payload.horizon_y,
            standard_lane_width_prior_m=payload.standard_lane_width_prior_m,
        )
        tw, th = calib.img_w, calib.img_h
        if frame.shape[1] != tw or frame.shape[0] != th:
            frame = cv2.resize(frame, (tw, th), interpolation=cv2.INTER_AREA)

        # Draw source trapezoid on perspective view
        persp = frame.copy()
        src = calib.src_pts.astype(np.int32)
        cv2.polylines(persp, [src.reshape(-1, 1, 2)], True, (0, 220, 255), 2, cv2.LINE_AA)
        for i, (x, y) in enumerate(src):
            cv2.circle(persp, (int(x), int(y)), 6, (0, 140, 255), -1, cv2.LINE_AA)
            cv2.putText(
                persp,
                ["TL", "TR", "BR", "BL"][i],
                (int(x) + 6, int(y) - 6),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.45,
                (255, 255, 255),
                1,
                cv2.LINE_AA,
            )

        geom = CameraGeometry(calib)
        bev = geom.warp_to_bev(frame)
        bev = _draw_guides(bev, calib)

        return {
            "frame_index": idx,
            "total_frames": total,
            "perspective_jpeg_b64": _encode_jpeg(persp),
            "bev_jpeg_b64": _encode_jpeg(bev),
            "calib": calibration_to_dict(calib),
        }

    return app
