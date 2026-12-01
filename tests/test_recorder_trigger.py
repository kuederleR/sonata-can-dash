"""Unit tests for recorder speed gate and config."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from recorder.config import (
    KMH_PER_MPH,
    RecorderConfig,
    apply_config_patch,
    load_config,
    save_config,
)
from recorder.trigger import RecorderMode, SpeedGate


class TestRecorderConfig(unittest.TestCase):
    def test_validate_start_must_exceed_stop(self) -> None:
        cfg = RecorderConfig(start_mph=35, stop_mph=45)
        self.assertTrue(cfg.validate())

    def test_apply_patch(self) -> None:
        cfg = RecorderConfig()
        nxt = apply_config_patch(cfg, {"start_mph": 50.0})
        self.assertEqual(nxt.start_mph, 50.0)
        self.assertEqual(cfg.start_mph, 45.0)

    def test_save_load_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.json"
            cfg = RecorderConfig(start_mph=42, stop_mph=30, camera_device="/dev/video1")
            save_config(cfg, path)
            loaded, err = load_config(path)
            self.assertIsNone(err)
            self.assertEqual(loaded.start_mph, 42)
            self.assertEqual(loaded.camera_device, "/dev/video1")


class TestSpeedGate(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = RecorderConfig(
            start_mph=45,
            stop_mph=35,
            start_hold_s=0.5,
            stop_hold_s=3.0,
            can_loss_grace_s=5.0,
        )
        self.gate = SpeedGate(self.cfg)
        self.start_kmh = 45 * KMH_PER_MPH
        self.stop_kmh = 35 * KMH_PER_MPH

    def _arm_recording(self, t0: float = 0.0) -> float:
        fast = self.start_kmh + 10
        t = t0
        for _ in range(20):
            if self.gate.step(fast, t):
                return t
            t += 0.1
        self.fail("gate never entered recording")
        return t

    def test_never_starts_below_threshold(self) -> None:
        t = 0.0
        for _ in range(100):
            self.assertFalse(self.gate.step(30 * KMH_PER_MPH, t))
            t += 0.1

    def test_starts_after_hold_above(self) -> None:
        t = 0.0
        fast = self.start_kmh + 5
        while t < 0.4:
            self.assertFalse(self.gate.step(fast, t))
            t += 0.1
        self.assertFalse(self.gate.step(fast, t))
        t += 0.1
        self.assertTrue(self.gate.step(fast, t))

    def test_holds_through_hysteresis_band(self) -> None:
        t = self._arm_recording()
        mid = (self.start_kmh + self.stop_kmh) / 2
        for i in range(50):
            t += 0.1
            self.assertTrue(self.gate.step(mid, t), f"failed at step {i}")

    def test_stops_after_hold_below_stop(self) -> None:
        t = self._arm_recording()
        slow = self.stop_kmh - 5
        for _ in range(29):
            t += 0.1
            self.assertTrue(self.gate.step(slow, t))
        t += 0.1
        self.assertTrue(self.gate.step(slow, t))
        t += 0.1
        self.assertFalse(self.gate.step(slow, t))

    def test_can_loss_grace_while_recording(self) -> None:
        t = self._arm_recording()
        t += 1.0
        self.assertTrue(self.gate.step(None, t))
        t += 5.0
        self.assertFalse(self.gate.step(None, t))

    def test_force_modes(self) -> None:
        self.gate.mode = RecorderMode.FORCE_ON
        self.assertTrue(self.gate.step(0, 0))
        self.gate.mode = RecorderMode.FORCE_OFF
        self.assertFalse(self.gate.step(200, 0))


if __name__ == "__main__":
    unittest.main()