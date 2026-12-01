"""Offline ego-lane tracker on dash footage."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np

# Allow `python -m lanes.tools.run_video` from repo root
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lanes.geometry import ensure_default_calibration  # noqa: E402
from lanes.tracker import EgoLaneTracker  # noqa: E402
from lanes.viz import draw_lane_overlay  # noqa: E402


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Run ego lane tracker on a video file")
    p.add_argument(
        "--video",
        type=Path,
        default=ROOT / "media" / "dash_footage.mp4",
    )
    p.add_argument(
        "--calib",
        type=Path,
        default=ROOT / "lanes" / "config" / "camera_calibration.json",
    )
    p.add_argument(
        "--seed",
        type=Path,
        default=ROOT / "lanes" / "config" / "camera_calibration.seed.json",
    )
    p.add_argument("--max-frames", type=int, default=0, help="0 = all frames")
    p.add_argument("--stride", type=int, default=1, help="Process every Nth frame")
    p.add_argument("--display", action="store_true", help="Show OpenCV window")
    p.add_argument("--save-overlay", type=Path, default=None)
    p.add_argument("--save-jsonl", type=Path, default=None)
    p.add_argument("--working-width", type=int, default=1280)
    p.add_argument("--working-height", type=int, default=720)
    p.add_argument(
        "--weights",
        type=Path,
        default=ROOT / "lanes" / "models" / "culane_res18.pth",
        help="CULane UFLD ResNet-18 checkpoint",
    )
    p.add_argument("--device", default=None, help="torch device, e.g. cpu or mps")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    if not args.video.is_file():
        print(f"Video not found: {args.video}", file=sys.stderr)
        return 1

    ensure_default_calibration(args.calib, args.seed)
    cap = cv2.VideoCapture(str(args.video))
    if not cap.isOpened():
        print(f"Cannot open video: {args.video}", file=sys.stderr)
        return 1

    src_fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    tracker = EgoLaneTracker(
        args.calib,
        working_size=(args.working_width, args.working_height),
        fps=src_fps,
        weights=args.weights,
        device=args.device,
    )
    print(f"Detector: UFLD CULane ResNet-18 on {tracker.detector.device}")

    writer = None
    jsonl = None
    if args.save_overlay:
        args.save_overlay.parent.mkdir(parents=True, exist_ok=True)
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(
            str(args.save_overlay),
            fourcc,
            max(1.0, src_fps / max(1, args.stride)),
            (args.working_width, args.working_height),
        )
    if args.save_jsonl:
        args.save_jsonl.parent.mkdir(parents=True, exist_ok=True)
        jsonl = args.save_jsonl.open("w", encoding="utf-8")

    times: list[float] = []
    locked = 0
    coasting = 0
    lost = 0
    frame_i = 0
    processed = 0

    print(f"Video: {args.video}")
    print(f"Calib: {args.calib}")
    print(f"Working size: {args.working_width}x{args.working_height} @ ~{src_fps:.1f} fps source")

    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if args.max_frames and processed >= args.max_frames:
            break
        if frame_i % max(1, args.stride) != 0:
            frame_i += 1
            continue

        t0 = time.perf_counter()
        result = tracker.process(frame)
        dt = time.perf_counter() - t0
        times.append(dt)

        if result.status == "LOCKED":
            locked += 1
        elif result.status == "COASTING":
            coasting += 1
        else:
            lost += 1

        overlay = draw_lane_overlay(
            cv2.resize(frame, (args.working_width, args.working_height)),
            result,
            bev=tracker.last_bev,
            points_xy=tracker.last_points,
            geom=tracker.geom,
        )

        if writer is not None:
            writer.write(overlay)
        if jsonl is not None:
            rec = result.to_dict()
            rec["frame_index"] = frame_i
            jsonl.write(json.dumps(rec) + "\n")

        if args.display:
            cv2.imshow("ego-lane", overlay)
            key = cv2.waitKey(1) & 0xFF
            if key in (27, ord("q")):
                break

        processed += 1
        frame_i += 1
        if processed % 60 == 0:
            mean_ms = 1000.0 * float(np.mean(times[-60:]))
            print(
                f"  processed={processed}  last_status={result.status}  "
                f"~{1000.0 / max(mean_ms, 1e-3):.1f} fps  ({mean_ms:.1f} ms)"
            )

    cap.release()
    if writer is not None:
        writer.release()
    if jsonl is not None:
        jsonl.close()
    if args.display:
        cv2.destroyAllWindows()

    if not times:
        print("No frames processed", file=sys.stderr)
        return 1

    arr = np.asarray(times, dtype=np.float64)
    mean_fps = 1.0 / float(np.mean(arr))
    min_fps = 1.0 / float(np.max(arr))
    p95_ms = 1000.0 * float(np.percentile(arr, 95))

    print("--- summary ---")
    print(f"frames: {processed}  LOCKED={locked}  COASTING={coasting}  LOST={lost}")
    print(f"mean FPS: {mean_fps:.1f}  min FPS: {min_fps:.1f}  p95 frame: {p95_ms:.1f} ms")
    if args.save_overlay:
        print(f"overlay: {args.save_overlay}")
    if args.save_jsonl:
        print(f"jsonl: {args.save_jsonl}")

    lock_rate = locked / processed
    if lock_rate < 0.2:
        print(
            "NOTE: low LOCKED rate — the overlay is still the image-space lane. "
            "Meters (d0, width) need a homography saved from the BEV calibrator.",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
