"""Tests for the site export helpers that need no network.

    cd backend/pipeline/cv && ../.venv/bin/python -m unittest discover -s tests
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import export_lap  # noqa: E402


class DialSamplesTest(unittest.TestCase):
    def test_keeps_lap_readings_and_fills_missing_rpm_and_drs(self):
        tel = {
            "lap_t": [-0.2, 0.1, 0.4, 0.7, 91.0],
            "speed_kmh": [280, 281.6, 283, None, 290],
            "throttle": [100, 104, 99.6, 100, 100],
            "brake": [0, 100, 0, 0, 0],
            "gear": [7, 7, 8, 8, 8],
            "rpm": [11000, 11100.4, None, 11300, 11400],
            "drs": [None, None, 12, None, None],
        }
        self.assertEqual(export_lap.dial_samples(tel, 90.0), [
            [0.1, 282, 100, 1, 7, 11100, 0],  # throttle clipped to 100, brake as 0/1
            [0.4, 283, 100, 0, 8, 0, 12],     # missing rpm becomes 0
        ])  # before the line, a missing speed and after the lap are all dropped


class FlyingLapsTest(unittest.TestCase):
    def test_drops_pit_out_and_slow_laps_per_part(self):
        starts = [(1, pd.Timestamp("2026-01-01T10:00:00Z")), (2, pd.Timestamp("2026-01-01T10:30:00Z"))]
        laps = [
            {"lap_number": 1, "lap_duration": 95.0, "date_start": "2026-01-01T10:05:00Z"},  # wet Q1
            {"lap_number": 2, "lap_duration": 150.0, "date_start": "2026-01-01T10:08:00Z"},  # cool-down
            {"lap_number": 3, "lap_duration": 80.0, "date_start": "2026-01-01T10:35:00Z"},  # dry Q2
            {"lap_number": 4, "lap_duration": 82.0, "date_start": "2026-01-01T10:40:00Z", "is_pit_out_lap": True},
            {"lap_number": 5, "lap_duration": None, "date_start": "2026-01-01T10:42:00Z"},
        ]
        kept = [l["lap_number"] for l in export_lap.flying_laps(laps, starts)]
        self.assertEqual(kept, [1, 3])  # the wet Q1 lap is not judged against the dry Q2 lap


class CornerMarkersTest(unittest.TestCase):
    def test_matches_corners_in_lap_order_with_names(self):
        # A square lap, 1000 units a side, one sample per 100 units; corners at three of its corners.
        side = np.arange(0, 1000, 100.0)
        x = np.r_[side, np.full(10, 1000.0), 1000 - side, np.zeros(10)]
        y = np.r_[np.zeros(10), side, np.full(10, 1000.0), 1000 - side]
        t = np.arange(len(x)) * 1.0
        circuit = {"corners": [
            {"number": 1, "trackPosition": {"x": 1000, "y": 0}},
            {"number": 2, "letter": "A", "trackPosition": {"x": 1000, "y": 1000}},
            {"number": 3, "trackPosition": {"x": 5000, "y": 5000}},  # never passed: left out
            {"number": 4, "trackPosition": {"x": 0, "y": 1000}},
        ]}
        names = {"1": {"name": "Sainte Dévote", "source": "https://example"}}
        out = export_lap.corner_markers(x, y, t, 40.0, circuit, names)
        self.assertEqual([m["turn"] for m in out], ["1", "2A", "4"])
        self.assertEqual(out[0]["name"], "Sainte Dévote")
        self.assertNotIn("name", out[1])
        self.assertEqual([m["pct"] for m in out], [25.0, 50.0, 75.0])


if __name__ == "__main__":
    unittest.main()
