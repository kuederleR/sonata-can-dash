"""Unit tests for segment store and sync ledger."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from recorder.files import (
    PathEscapeError,
    RecordingLockedError,
    SegmentStore,
    SyncLedger,
    resolve_segment_dir,
)
from recorder.session import RECORDING_MARKER


class TestPathJail(unittest.TestCase):
    def test_invalid_id(self) -> None:
        with self.assertRaises(PathEscapeError):
            resolve_segment_dir(Path("/tmp/r"), "../etc/passwd")

    def test_traversal(self) -> None:
        with self.assertRaises(PathEscapeError):
            resolve_segment_dir(Path("/tmp/r"), "2026-01-01/../../../etc")


class TestSegmentStore(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name) / "recordings"
        self.root.mkdir()
        self.ledger_path = Path(self.td.name) / "synced.json"
        self.store = SegmentStore(self.root, SyncLedger(self.ledger_path))
        day = "2026-11-30"
        stamp = "20261130T120000Z"
        seg = self.root / day / stamp
        seg.mkdir(parents=True)
        (seg / "segment.json").write_text(
            json.dumps({"clean": True, "duration_s": 12.5}),
            encoding="utf-8",
        )
        (seg / "video.mp4").write_bytes(b"\x00\x00")
        self.seg_id = f"{day}/{stamp}"

    def tearDown(self) -> None:
        self.td.cleanup()

    def test_list_not_synced(self) -> None:
        listed = self.store.list_segments(synced_filter="no")
        self.assertEqual(len(listed["days"]), 1)
        seg = listed["days"][0]["segments"][0]
        self.assertFalse(seg["synced"])

    def test_synced_filter_hides_unsynced(self) -> None:
        listed = self.store.list_segments(synced_filter="yes")
        self.assertEqual(listed["days"], [])

    def test_recording_lock(self) -> None:
        seg_dir = self.root / "2026-11-30" / "20261130T120000Z"
        (seg_dir / RECORDING_MARKER).write_text("", encoding="utf-8")
        with self.assertRaises(RecordingLockedError):
            self.store.assert_mutable(self.seg_id)

    def test_delete_removes_ledger(self) -> None:
        self.store.ledger.mark_synced(self.seg_id, size_bytes=10, dest="user@host:~/x")
        self.store.delete_segments([self.seg_id])
        self.assertFalse(self.store.ledger.is_synced(self.seg_id))


if __name__ == "__main__":
    unittest.main()