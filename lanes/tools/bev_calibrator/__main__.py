"""python -m lanes.tools.bev_calibrator"""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from lanes.tools.bev_calibrator.app import create_app


def main() -> None:
    root = Path(__file__).resolve().parents[3]
    parser = argparse.ArgumentParser(description="Browser BEV / homography calibrator")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument(
        "--video",
        type=Path,
        default=root / "media" / "dash_footage.mp4",
        help="Source video for sample frames",
    )
    parser.add_argument(
        "--calib",
        type=Path,
        default=root / "lanes" / "config" / "camera_calibration.json",
        help="Active calibration JSON path (read/write)",
    )
    parser.add_argument(
        "--seed",
        type=Path,
        default=root / "lanes" / "config" / "camera_calibration.seed.json",
    )
    args = parser.parse_args()

    app = create_app(video_path=args.video, calib_path=args.calib, seed_path=args.seed)
    print(f"BEV calibrator: http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
