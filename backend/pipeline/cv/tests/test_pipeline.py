"""Tests on synthetic frames and traces; no footage or network needed.

    cd backend/pipeline/cv && ../.venv/bin/python -m unittest discover -s tests
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import clean  # noqa: E402
import extract  # noqa: E402
import profiles  # noqa: E402
import validate  # noqa: E402
from overlay import GlyphLibrary, OverlayReader, read_bar  # noqa: E402

W, H = 1280, 720
GREEN_BGR = (60, 200, 40)
RED_BGR = (40, 30, 220)

PROFILE = {
    "name": "synthetic",
    "calibrated": True,
    "rois": {
        "speed": {"kind": "digits", "box": [0.40, 0.80, 0.12, 0.08], "min": 0, "max": 380},
        "gear": {"kind": "digits", "box": [0.53, 0.80, 0.05, 0.08], "min": 1, "max": 8},
        "throttle": {"kind": "bar", "box": [0.40, 0.90, 0.20, 0.02], "axis": "x", "origin": "start",
                     "hsv_low": [40, 80, 80], "hsv_high": [90, 255, 255]},
        "brake": {"kind": "bar", "box": [0.40, 0.93, 0.20, 0.02], "axis": "x", "origin": "start",
                  "hsv_low": [170, 80, 80], "hsv_high": [10, 255, 255]},
    },
}


def draw_frame(speed: int, gear: int, throttle: float, brake: float) -> np.ndarray:
    """A dark frame with a fake overlay at the PROFILE positions."""
    prof = profiles.parse(PROFILE)
    frame = np.full((H, W, 3), 25, np.uint8)
    for name, text in (("speed", str(speed)), ("gear", str(gear))):
        x0, y0, x1, y1 = prof.rois[name].pixels(W, H)
        cv2.rectangle(frame, (x0, y0), (x1, y1), (15, 15, 15), -1)
        cv2.putText(frame, text, (x0 + 6, y1 - 12), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (245, 245, 245), 3, cv2.LINE_AA)
    for name, level, colour in (("throttle", throttle, GREEN_BGR), ("brake", brake, RED_BGR)):
        x0, y0, x1, y1 = prof.rois[name].pixels(W, H)
        cv2.rectangle(frame, (x0, y0), (x1 - 1, y1 - 1), (60, 60, 60), -1)
        fill = round((x1 - x0) * level / 100)
        if fill > 0:
            cv2.rectangle(frame, (x0, y0), (x0 + fill - 1, y1 - 1), colour, -1)
    return frame


class OverlayTests(unittest.TestCase):
    def setUp(self):
        self.reader = OverlayReader(profiles.parse(PROFILE))

    def test_reads_digits_and_bars(self):
        for speed, gear, thr, brk in [(87, 2, 0, 100), (312, 8, 100, 0), (243, 6, 55, 0), (5, 1, 20, 35)]:
            with self.subTest(speed=speed):
                v = self.reader.read(draw_frame(speed, gear, thr, brk))
                self.assertEqual(v["speed"], speed)
                self.assertEqual(v["gear"], gear)
                self.assertAlmostEqual(v["throttle"], thr, delta=2)
                self.assertAlmostEqual(v["brake"], brk, delta=2)

    def test_digit_cache_avoids_repeat_ocr(self):
        frame = draw_frame(200, 7, 100, 0)
        self.reader.read(frame)
        calls = self.reader.digits.ocr_calls
        self.reader.read(frame)
        self.assertEqual(self.reader.digits.ocr_calls, calls)

    def test_every_digit_and_few_ocr_calls(self):
        values = [305, 100, 290, 187, 246, 333, 58, 74, 219, 308, 111, 96, 120, 207]
        for s in values:
            with self.subTest(speed=s):
                self.assertEqual(self.reader.read(draw_frame(s, 3, 0, 0))["speed"], s)
        # One shape per digit, so OCR runs only a little more than ten times however many frames are read.
        self.assertLessEqual(self.reader.digits.ocr_calls, 25)

    def test_glyph_library_round_trip_is_frozen(self):
        for s in (94, 187, 130, 302, 256):  # every digit 0-9
            self.reader.read(draw_frame(s, 3, 0, 0))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "glyphs.json"
            self.reader.digits.glyphs.save(path)
            loaded = GlyphLibrary.load(path)
            reader = OverlayReader(profiles.parse(PROFILE))
            reader.digits.glyphs = loaded
            self.assertEqual(reader.read(draw_frame(250, 3, 0, 0))["speed"], 250)
            self.assertEqual(loaded.ocr_calls, 0)

    def test_out_of_range_digits_are_empty(self):
        v = self.reader.read(draw_frame(200, 9, 0, 0))
        self.assertIsNone(v["gear"])

    def test_bar_from_end_and_vertical(self):
        roi = profiles.parse({"name": "x", "rois": {"throttle": {
            "kind": "bar", "box": [0, 0, 1, 1], "axis": "y", "origin": "end",
            "hsv_low": [40, 80, 80], "hsv_high": [90, 255, 255]}}}).rois["throttle"]
        crop = np.full((100, 10, 3), 60, np.uint8)
        crop[70:, :] = GREEN_BGR  # bottom 30% filled
        self.assertAlmostEqual(read_bar(crop, roi), 30, delta=1)


class ProfileTests(unittest.TestCase):
    def test_shipped_profiles_parse(self):
        for path in profiles.PROFILE_DIR.glob("*.json"):
            with self.subTest(profile=path.name):
                if path.name.endswith(".glyphs.json"):  # reviewed glyph library, not a profile
                    lib = GlyphLibrary.load(path)
                    self.assertTrue(lib.labels and all(label and label.isdigit() for label in lib.labels))
                else:
                    profiles.load(str(path))

    def test_rejects_box_outside_frame(self):
        bad = {"name": "bad", "rois": {"speed": {"kind": "digits", "box": [0.9, 0.9, 0.2, 0.05]}}}
        with self.assertRaises(ValueError):
            profiles.parse(bad)


class CleanTests(unittest.TestCase):
    def test_rejects_dropped_digit_and_interpolates(self):
        t = np.arange(0, 1, 0.04)
        speed = np.linspace(300, 310, len(t))
        speed[10] = 31.0   # dropped digit
        speed[15] = np.nan  # missed read
        out = clean.clean(t, {"speed": speed})["speed"]
        self.assertFalse(np.isnan(out).any())
        self.assertAlmostEqual(out[10], np.linspace(300, 310, len(t))[10], delta=0.5)

    def test_keeps_hard_braking(self):
        t = np.arange(0, 2, 0.04)
        speed = np.clip(320 - 5.5 * 9.81 * 3.6 * t, 80, None)  # 5.5 g stop
        out = clean.reject_speed_outliers(t, speed)
        self.assertFalse(np.isnan(out).any())

    def test_long_gap_stays_empty(self):
        t = np.arange(0, 2, 0.04)
        speed = np.full(len(t), 200.0)
        speed[10:30] = np.nan  # 0.8 s gap
        out = clean.interpolate_gaps(t, speed)
        self.assertTrue(np.isnan(out[10:30]).all())

    def test_gear_mode_removes_single_frame_misread(self):
        gear = np.array([5, 5, 5, 3, 5, 5, 6, 6, 6, 6], float)
        out = clean.rolling_mode(gear)
        self.assertEqual(out[3], 5)
        self.assertEqual(out[-1], 6)


class ValidateTests(unittest.TestCase):
    def _ref(self):
        t = np.arange(0, 80, 1 / 3.7)
        speed = 220 + 80 * np.sin(t / 4) + 20 * np.sin(t * 1.3)
        return pd.DataFrame({
            "t": t, "speed": speed,
            "n_gear": np.clip(np.round(speed / 45), 1, 8),
            "throttle": np.where(np.diff(speed, prepend=speed[0]) >= 0, 100, 0),
            "brake": np.where(np.diff(speed, prepend=speed[0]) < -3, 100, 0),
        })

    def test_align_recovers_offset_and_metrics_pass(self):
        ref = self._ref()
        offset = 6.37
        cv_t = np.arange(0, 95, 1 / 50)
        tau = cv_t - offset
        cv = {
            "t": cv_t,
            "speed": np.interp(tau, ref["t"], ref["speed"], left=np.nan, right=np.nan),
            "gear": np.interp(tau, ref["t"], ref["n_gear"], left=np.nan, right=np.nan).round(),
            "throttle": np.interp(tau, ref["t"], ref["throttle"], left=np.nan, right=np.nan),
            "brake": np.interp(tau, ref["t"], ref["brake"], left=np.nan, right=np.nan),
        }
        found = validate.align(cv["t"], cv["speed"], ref["t"].to_numpy(), ref["speed"].to_numpy())
        self.assertAlmostEqual(found, offset, delta=0.02)
        m = validate.metrics(cv, ref, found)
        self.assertLess(m["speed_mae_kmh"], 0.5)
        self.assertTrue(m["passed"]["speed_mae_kmh"])
        self.assertGreaterEqual(m["coverage"], 0.99)


class ExtractEndToEndTests(unittest.TestCase):
    def test_extract_on_synthetic_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            video = tmp / "clip.avi"
            fps = 25
            writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), fps, (W, H))
            speeds = [int(150 + 3 * i) for i in range(30)]
            for i, s in enumerate(speeds):
                writer.write(draw_frame(s, 4 if i < 15 else 5, 100 if i < 20 else 0, 0 if i < 20 else 80))
            writer.release()
            profile_path = tmp / "synthetic.json"
            profile_path.write_text(json.dumps(PROFILE))
            out = tmp / "run.json"

            code = extract.main(["--source", str(video), "--profile", str(profile_path), "--out", str(out)])
            self.assertEqual(code, 0)
            run = json.loads(out.read_text())
            self.assertEqual(run["frames_analyzed"], 30)
            self.assertEqual(run["cv_pipeline_version"], extract.CV_PIPELINE_VERSION)
            self.assertGreater(run["confidence_score"], 0.95)
            self.assertEqual(run["samples"]["speed_kmh"][:5], [float(s) for s in speeds[:5]])
            self.assertEqual(run["samples"]["gear"][-1], 5)

    def test_refuses_uncalibrated_profile(self):
        code = extract.main(["--source", "unused.mp4", "--profile", "f1-onboard-2024", "--out", "/dev/null"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
