"""Pole-lap timer reading and clock fitting, on synthetic crops and timer reads.

    cd backend/pipeline/cv && ../.venv/bin/python -m unittest discover -s tests
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import polelap  # noqa: E402
from overlay import LapTimerReader, GlyphLibrary, parse_laptime, segment_glyphs  # noqa: E402

FPS = 50.0


def timer_crop(text: str, noisy: bool = False) -> np.ndarray:
    """White italic digits on a flat dark box, like the pole-lap timer."""
    crop = np.full((60, 300, 3), 35, np.uint8)
    if noisy:
        crop = np.random.default_rng(0).integers(0, 255, crop.shape, dtype=np.uint8)
    cv2.putText(crop, text, (40, 46), cv2.FONT_HERSHEY_SIMPLEX | cv2.FONT_ITALIC, 1.4, (245, 245, 245), 3,
                cv2.LINE_AA)
    return crop


class ParseTests(unittest.TestCase):
    def test_formats_by_digit_count(self):
        self.assertEqual(parse_laptime("05"), ("running", 0.5))
        self.assertEqual(parse_laptime("155"), ("running", 15.5))
        self.assertEqual(parse_laptime("1105"), ("running", 70.5))
        self.assertEqual(parse_laptime("30777"), ("split", 30.777))
        kind, value = parse_laptime("128197")
        self.assertEqual(kind, "split")
        self.assertAlmostEqual(value, 88.197)

    def test_rejects_impossible(self):
        self.assertIsNone(parse_laptime("1705"))     # 1:70.5
        self.assertIsNone(parse_laptime("1"))
        self.assertIsNone(parse_laptime("1234567"))


class SegmentTests(unittest.TestCase):
    def test_splits_touching_characters(self):
        binary = np.full((50, 120), 255, np.uint8)
        binary[10:40, 10:30] = 0   # one character
        binary[10:40, 40:84] = 0   # two characters touching ("44")
        self.assertEqual(len(segment_glyphs(binary)), 3)

    def test_drops_specks(self):
        binary = np.full((50, 120), 255, np.uint8)
        binary[10:40, 10:30] = 0
        for x in range(40, 110, 10):
            binary[20:26, x:x + 5] = 0   # dotted background, well under the digit height
        self.assertEqual(len(segment_glyphs(binary)), 1)


class TimerReaderTests(unittest.TestCase):
    def test_reads_running_and_split(self):
        reader = LapTimerReader(GlyphLibrary())
        # Learn every digit first; a fresh library labels shapes as it meets them.
        for text in ("94.5", "18.7", "30.2", "56.1"):
            reader.read_full(timer_crop(text))
        self.assertEqual(reader.read_full(timer_crop("15.5")), ("running", 15.5))
        kind, value = reader.read_full(timer_crop("1:10.5"))
        self.assertEqual(kind, "running")
        self.assertAlmostEqual(value, 70.5)
        kind, value = reader.read_full(timer_crop("30.777"))
        self.assertEqual(kind, "split")
        self.assertAlmostEqual(value, 30.777)

    def test_ignores_crop_without_flat_box(self):
        reader = LapTimerReader(GlyphLibrary())
        self.assertIsNone(reader.read_full(timer_crop("15.5", noisy=True)))


def synthetic_rows(lap_start: float = 4.44, duration: float = 88.197, splits=(30.777, 39.85, 17.57),
                   delay: float = 0.25) -> list:
    """Timer reads as the broadcast graphic would give them, frame by frame."""
    rows = []
    elapsed = np.cumsum(splits)
    for i in range(int(100 * FPS)):
        t = i / FPS
        lap_t = t - lap_start
        shown = [k for k, x in enumerate(elapsed) if x + delay <= lap_t < x + delay + 4.0]
        if t < 1.0 or lap_t > duration + delay + 4.0:
            rows.append((t, None, np.nan))
        elif shown:
            value = duration if shown[0] == len(splits) - 1 else splits[shown[0]]
            rows.append((t, "split", value))
        elif lap_t < 0:
            rows.append((t, "running", 0.0))
        else:
            value = np.floor(lap_t * 10 + 1e-9) / 10
            # Rollover glitch: for two frames after a whole second, the old seconds are still drawn.
            frac = lap_t - np.floor(lap_t)
            if np.isclose(value % 1, 0) and value >= 1 and frac < 2 / FPS:
                value -= 1
            rows.append((t, "running", round(value, 1)))
    return rows


class ClockTests(unittest.TestCase):
    def test_fits_lap_start_and_drops_rollovers(self):
        clock = polelap.fit_lap_clock(synthetic_rows(), 1 / FPS)
        self.assertAlmostEqual(clock["lap_start_video_s"], 4.44, delta=0.03)
        self.assertAlmostEqual(clock["rate"], 1.0, delta=0.001)
        self.assertGreater(clock["rollover_frames_dropped"], 0)
        self.assertGreaterEqual(clock["consistency"], 0.99)

    def test_splits_and_checks(self):
        rows = synthetic_rows()
        clock = polelap.fit_lap_clock(rows, 1 / FPS)
        events = polelap.split_events(rows)
        self.assertEqual([e["value"] for e in events], [30.777, 39.85, 88.197])
        # The last sector split is replaced by the lap time in this synthetic feed: only two sectors read.
        lap = {"lap_duration": 88.197, "duration_sector_1": 30.777, "duration_sector_2": 39.85,
               "duration_sector_3": 17.57}
        check = polelap.check_splits(events, clock, lap)
        self.assertTrue(check["lap_time_match"])
        self.assertFalse(check["sector_match"])  # needs all three sector splits

    def test_pick_lap_by_final_time(self):
        laps = [{"lap_number": n, "lap_duration": d, "date_start": "2024-04-06T06:00:00"}
                for n, d in ((3, 89.004), (7, 88.197), (9, 88.5))]
        self.assertEqual(polelap.pick_lap(laps, 88.197, None)["lap_number"], 7)
        self.assertEqual(polelap.pick_lap(laps, 88.197, 9)["lap_number"], 9)


class IdentifyTests(unittest.TestCase):
    def test_race_from_title(self):
        self.assertEqual(polelap.race_from_title("Max Verstappen's Pole Lap | 2024 Japanese Grand Prix | Pirelli"),
                         (2024, "Japanese Grand Prix"))
        self.assertEqual(polelap.race_from_title("Max Verstappen's FIFTH Pole at the Red Bull Ring! | "
                                                 "2024 Austrian Grand Prix | Pirelli"), (2024, "Austrian Grand Prix"))
        self.assertIsNone(polelap.race_from_title("Top 10 Onboards | Qatar Airways"))

    def test_names_match_without_accents(self):
        self.assertEqual(polelap._norm("São Paulo Grand Prix"), polelap._norm("Sao Paulo Grand Prix"))

    def test_driver_from_lap_time(self):
        laps = [{"driver_number": 1, "lap_duration": 88.197}, {"driver_number": 11, "lap_duration": 88.263},
                {"driver_number": 1, "lap_duration": 89.0}, {"driver_number": 4, "lap_duration": None}]
        self.assertEqual(polelap.find_driver(laps, 88.197), 1)
        with self.assertRaises(SystemExit):
            polelap.find_driver(laps, 87.5)  # nobody set that time

    def test_identical_lap_times_split_by_sectors(self):
        # 2024 Canada: Russell (63) and Verstappen (1) both set 1:12.000.
        laps = [{"driver_number": 63, "lap_duration": 72.0, "duration_sector_1": 16.0,
                 "duration_sector_2": 22.5, "duration_sector_3": 33.5},
                {"driver_number": 1, "lap_duration": 72.0, "duration_sector_1": 16.1,
                 "duration_sector_2": 22.3, "duration_sector_3": 33.6}]
        with self.assertRaises(SystemExit):
            polelap.find_driver(laps, 72.0)
        self.assertEqual(polelap.find_driver(laps, 72.0, [16.0, 22.5, 33.5]), 63)

    def test_estimated_placement_uses_profile_offset(self):
        import profiles
        clock = {"lap_start_video_s": 4.44}
        split = {"split_delay_s": 0.246}
        prof = profiles.parse({"name": "x", "rois": {}, "clock_offset": {"mean_s": 0.355, "sd_s": 0.068, "n": 16}})
        a = polelap.initial_alignment(clock, split, prof)
        self.assertAlmostEqual(a["lap_start_video_s"], 4.795)
        self.assertTrue(a["estimated"])
        self.assertFalse(a["verified"])
        self.assertAlmostEqual(a["uncertainty_s"], 0.136)
        bare = polelap.initial_alignment(clock, split, profiles.parse({"name": "y", "rois": {}}))
        self.assertEqual(bare["lap_start_video_s"], 4.44)

    def test_run_ids(self):
        import batch_polelap
        self.assertEqual(batch_polelap.run_id("Lando Norris’ Pole Lap | 2024 Sao Paulo Grand Prix | Pirelli"),
                         "2024-sao-paulo-pole")


class FolderModeTests(unittest.TestCase):
    def test_matches_video_and_separate_audio_by_race(self):
        import subprocess
        import tempfile
        import batch_polelap
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            mk = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi"]
            subprocess.run(mk + ["-i", "testsrc=size=64x36:rate=5:duration=1", "-an",
                                 str(d / "Lando Norris' Pole Lap 2024 Sao Paulo Grand Prix Pirelli.mp4")], check=True)
            subprocess.run(mk + ["-i", "sine=frequency=440:duration=1",
                                 str(d / "Lando Norris’ Pole Lap  2024 São Paulo Grand Prix  Pirelli.m4a")], check=True)
            subprocess.run(mk + ["-i", "testsrc=size=64x36:rate=5:duration=1",
                                 str(d / "George Russell's Pole Lap 2024 Las Vegas Grand Prix.mp4")], check=True)
            subprocess.run(mk + ["-i", "testsrc=size=64x36:rate=5:duration=1",
                                 str(d / "360 CAM Lando Takes Pole 2024 Sao Paulo Grand Prix - FORMULA 1.mp4")], check=True)
            video, audio = batch_polelap.local_files(d, "Lando Norris’ Pole Lap | 2024 Sao Paulo Grand Prix | Pirelli")
            self.assertEqual(video.suffix, ".mp4")
            self.assertIn("Sao Paulo", video.name)
            self.assertEqual(audio.suffix, ".m4a")
            self.assertEqual(batch_polelap.local_files(d, "x | 2024 Miami Grand Prix | Pirelli"), (None, None))


if __name__ == "__main__":
    unittest.main()
