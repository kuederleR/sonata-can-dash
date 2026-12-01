"""Reader manager: simulator offer when bus is silent."""

from __future__ import annotations

import unittest

from can_reader.manager import _health_has_can_data


class TestHealthHasCanData(unittest.TestCase):
    def test_simulator_counts_as_data(self) -> None:
        self.assertTrue(_health_has_can_data({"interface": "simulator", "frames_per_sec": 0}))

    def test_fps_counts(self) -> None:
        self.assertTrue(_health_has_can_data({"frames_per_sec": 12, "interface": "socketcan:can0"}))

    def test_idle_bus(self) -> None:
        self.assertFalse(
            _health_has_can_data(
                {"frames_per_sec": 0, "connected": True, "last_frame_age_s": 5.0}
            )
        )


if __name__ == "__main__":
    unittest.main()