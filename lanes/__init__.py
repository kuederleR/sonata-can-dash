"""Ego lane tracking: row-anchor polylines in image space, meters derived after."""

from __future__ import annotations

__all__ = ["EgoLaneResult", "EgoLaneTracker"]


def __getattr__(name: str):
    if name == "EgoLaneResult":
        from lanes.schema import EgoLaneResult

        return EgoLaneResult
    if name == "EgoLaneTracker":
        from lanes.tracker import EgoLaneTracker

        return EgoLaneTracker
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
