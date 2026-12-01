"""Engine-sound alignment on synthetic audio (no footage or network needed).

    cd backend/pipeline/cv && ../.venv/bin/python -m unittest discover -s tests
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import audio_sync  # noqa: E402

SR = audio_sync.SAMPLE_RATE
LAP_S = 60.0


def rpm_trace(t: np.ndarray) -> np.ndarray:
    """Upshifts every ~1.3 s on the straights, a dip to 7000 rpm for each braking zone."""
    out = np.empty_like(t)
    for i, x in enumerate(t):
        phase = x % 9.0
        if phase < 6.5:      # accelerating through the gears
            out[i] = 9500 + 2300 * ((phase % 1.3) / 1.3)
        else:                # braking and downshifting, then the next straight
            out[i] = 11800 - 4800 * min(1.0, (phase - 6.5) / 0.8)
    return out


def synth_audio(lap_start: float, seconds: float = 75.0, noise: float = 0.6, seed: int = 0,
                harmonics: int = 2) -> np.ndarray:
    tau = np.arange(int(seconds * SR)) / SR
    lap_t = np.clip(tau - lap_start, 0, LAP_S)
    rpm = rpm_trace(lap_t)
    phase = 2 * np.pi * np.cumsum(1.5 * rpm / 60.0) / SR   # half-order comb, as real onboard audio shows
    rng = np.random.default_rng(seed)
    tone = sum(np.sin(k * phase) / k ** 0.5 for k in range(1, harmonics + 1))
    return (tone + noise * rng.standard_normal(len(tau))).astype(np.float32)


def openf1_like(seed: int = 1) -> tuple[np.ndarray, np.ndarray]:
    """rpm sampled at about 3.7 Hz with irregular spacing, as OpenF1 car_data is."""
    rng = np.random.default_rng(seed)
    t = np.cumsum(rng.uniform(0.2, 0.34, 400))
    t = t[t <= LAP_S]
    return t, rpm_trace(t)


def run_align(x: np.ndarray, centre: float = 4.44) -> dict:
    lap_t, rpm = openf1_like()
    times, L = audio_sync.log_spectrogram(x)
    logp, good = audio_sync.pitch_track(times, L, audio_sync.reference_time(lap_t, rpm, centre))
    return audio_sync.align(times, logp, good, lap_t, rpm, centre=centre)


class AudioAlignTests(unittest.TestCase):
    def test_finds_lap_start_between_timer_readings(self):
        # The real case: the engine sits on neither timer reading.
        result = run_align(synth_audio(4.82, harmonics=8))
        self.assertAlmostEqual(result["lap_start_video_s"], 4.82, delta=0.03)
        self.assertLessEqual(result["segment_spread_s"], audio_sync.MAX_SEGMENT_SPREAD_S)
        v = audio_sync.verdict(result, clock_start=4.44, split_start=4.686)
        self.assertTrue(v["verified"])
        self.assertIsNone(v["agrees_with"])

    def test_agrees_with_clock_when_it_is_right(self):
        result = run_align(synth_audio(4.44, harmonics=2, noise=1.5))
        self.assertAlmostEqual(result["lap_start_video_s"], 4.44, delta=0.03)
        v = audio_sync.verdict(result, clock_start=4.44, split_start=4.686)
        self.assertTrue(v["verified"])
        self.assertEqual(v["agrees_with"], "running clock")

    def test_noise_is_not_verified(self):
        x = np.random.default_rng(3).standard_normal(int(75 * SR)).astype(np.float32)
        v = audio_sync.verdict(run_align(x), clock_start=4.44, split_start=4.686)
        self.assertFalse(v["verified"])


if __name__ == "__main__":
    unittest.main()
