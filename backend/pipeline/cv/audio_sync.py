"""Align a pole-lap sync to the engine sound.

    python audio_sync.py data/runs/<run-id>.json --audio <file-with-audio>

polelap.py places official telemetry on the video using the broadcaster's lap
timer, but the timer graphics, OpenF1's lap start time and OpenF1's car_data
clock are separate systems that need not agree to the tenth (on the 2024
Japanese GP video the clock and the splits already disagree by 0.25 s). The
engine note comes from the car itself: its pitch follows engine speed, so the
offset at which OpenF1 `rpm` best follows the pitch in the audio is where the
telemetry belongs on the video. When that offset is clear and consistent
across the lap, it replaces the timer's and the run is marked verified.
See SPEC.md, "Pole-lap videos".
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

SAMPLE_RATE = 8000
WINDOW_S = 0.1              # analysis window; the engine's harmonic comb is resolved at 10 Hz
HOP_S = 0.01
LOG_BAND_HZ = (150.0, 2400.0)
LOG_BINS = 900              # log-frequency bins: a shift of one bin is a 0.31% change of pitch
MAX_SHIFT_BINS = 300        # pitch range tracked: about x0.4 to x2.5 of the reference
GOOD_FRAME_PCT = 30         # frames whose comb match is in the weakest 30% are ignored
SEARCH_S = 1.0              # search +/- this around the clock's lap start
STEP_S = 0.01
MIN_RPM = 4000
REF_WINDOW_S = 1.0          # reference spectrum: audio around the steadiest high-rpm moment
SEGMENTS = 3                # the lap is also fitted in thirds to check the answer is stable
MAX_SEGMENT_SPREAD_S = 0.10
MAX_ERROR_RATIO = 0.6       # best error must be this far below the typical error over the search
AGREE_S = 0.06              # a timer reading this close to the audio's offset counts as agreeing


def load_audio(path: str | Path, sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Mono float32 samples via ffmpeg (any container yt-dlp or a phone produces)."""
    cmd = ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(sample_rate), "-f", "f32le", "-"]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg could not decode {path}: {proc.stderr.decode()[-300:]}")
    samples = np.frombuffer(proc.stdout, dtype=np.float32)
    if samples.size == 0:
        raise RuntimeError(f"{path} has no audio track")
    return samples


def log_spectrogram(x: np.ndarray, sample_rate: int = SAMPLE_RATE) -> tuple[np.ndarray, np.ndarray]:
    """(times, L): log magnitude on a log-frequency axis, standardised per frame.

    On a log-frequency axis a change of engine speed moves the whole harmonic
    comb sideways by the same amount, whichever harmonics are loudest.
    """
    win = round(WINDOW_S * sample_rate)
    hop = round(HOP_S * sample_rate)
    if len(x) < win:
        raise ValueError("audio shorter than one analysis window")
    starts = np.arange(0, len(x) - win + 1, hop)
    frames = np.lib.stride_tricks.sliding_window_view(x, win)[starts] * np.hanning(win)
    mag = np.abs(np.fft.rfft(frames, axis=1))
    freqs = np.fft.rfftfreq(win, 1 / sample_rate)
    grid = np.geomspace(*LOG_BAND_HZ, LOG_BINS)
    # Linear interpolation onto the log grid, vectorised over frames.
    pos = np.interp(grid, freqs, np.arange(len(freqs)))
    lo = np.floor(pos).astype(int)
    w = pos - lo
    L = np.log1p(mag[:, lo] * (1 - w) + mag[:, np.minimum(lo + 1, len(freqs) - 1)] * w)
    L = (L - L.mean(axis=1, keepdims=True)) / (L.std(axis=1, keepdims=True) + 1e-9)
    return (starts + win / 2) / sample_rate, L


def reference_time(lap_t: np.ndarray, rpm: np.ndarray, lap_start: float) -> float:
    """Video time of the steadiest high-rpm stretch, where a small offset error barely changes the pitch."""
    best, best_std = None, np.inf
    for c in np.arange(lap_t[0] + 2, lap_t[-1] - 2, 0.25):
        m = (lap_t >= c - 1.5) & (lap_t <= c + 1.5)
        if m.sum() < 5 or np.median(rpm[m]) < np.percentile(rpm, 60):
            continue
        s = float(np.std(rpm[m]) / np.mean(rpm[m]))
        if s < best_std:
            best, best_std = c, s
    if best is None:
        raise ValueError("no steady stretch in the rpm trace to take a reference spectrum from")
    return lap_start + float(best)


def pitch_track(times: np.ndarray, L: np.ndarray, ref_t: float) -> tuple[np.ndarray, np.ndarray]:
    """(log pitch relative to the reference, usable-frame mask) for every frame."""
    ref = L[(times >= ref_t - REF_WINDOW_S / 2) & (times <= ref_t + REF_WINDOW_S / 2)].mean(axis=0)
    ref = (ref - ref.mean()) / (ref.std() + 1e-9)
    n = 1 << int(np.ceil(np.log2(2 * LOG_BINS)))
    corr = np.fft.irfft(np.fft.rfft(L, n, axis=1) * np.conj(np.fft.rfft(ref, n)), n, axis=1)
    lags = np.r_[np.arange(0, MAX_SHIFT_BINS + 1), np.arange(-MAX_SHIFT_BINS, 0)]
    cand = np.concatenate([corr[:, :MAX_SHIFT_BINS + 1], corr[:, -MAX_SHIFT_BINS:]], axis=1)
    k = np.argmax(cand, axis=1)
    strength = cand[np.arange(len(k)), k]
    dlog = np.log(LOG_BAND_HZ[1] / LOG_BAND_HZ[0]) / (LOG_BINS - 1)
    good = strength > np.percentile(strength, GOOD_FRAME_PCT)
    return lags[k] * dlog, good


def _error(times, logp, good, lap_t, log_rpm, lap_start, lo=None, hi=None) -> float:
    """Median absolute log-pitch error after removing the constant (unknown engine order)."""
    q = times - lap_start
    m = good & (q >= max(lap_t[0], lo if lo is not None else -np.inf)) & (q <= min(lap_t[-1], hi if hi is not None else np.inf))
    if m.sum() < 100:
        return np.inf
    d = logp[m] - np.interp(q[m], lap_t, log_rpm)
    return float(np.median(np.abs(d - np.median(d))))


def align(times, logp, good, lap_t, rpm, centre: float, search_s: float = SEARCH_S) -> dict:
    keep = rpm >= MIN_RPM
    lap_t, log_rpm = lap_t[keep], np.log(rpm[keep])
    offsets = np.round(np.arange(centre - search_s, centre + search_s + STEP_S / 2, STEP_S), 3)
    errs = np.array([_error(times, logp, good, lap_t, log_rpm, o) for o in offsets])
    if not np.isfinite(errs).any():
        raise ValueError("no usable overlap between the audio and the lap's rpm trace")
    i = int(np.nanargmin(errs))
    edges = np.linspace(lap_t[0], lap_t[-1], SEGMENTS + 1)
    segments = []
    for lo, hi in zip(edges, edges[1:]):
        e = np.array([_error(times, logp, good, lap_t, log_rpm, o, lo, hi) for o in offsets])
        segments.append(float(offsets[int(np.argmin(e))]))
    return {
        "lap_start_video_s": float(offsets[i]),
        "rpm_error_pct": round((float(np.exp(errs[i])) - 1) * 100, 3),
        "error_ratio": round(float(errs[i] / np.median(errs[np.isfinite(errs)])), 3),
        "segments_s": segments,
        "segment_spread_s": round(max(segments) - min(segments), 3),
        "curve": {float(o): float(e) for o, e in zip(offsets, errs)},
    }


def verdict(result: dict, clock_start: float, split_start: float | None) -> dict:
    out: dict = {"verified": False, "agrees_with": None}
    if result["segment_spread_s"] > MAX_SEGMENT_SPREAD_S:
        out["reason"] = (f"thirds of the lap disagree by {result['segment_spread_s']:.2f}s "
                         f"(limit {MAX_SEGMENT_SPREAD_S}s): no stable match")
        return out
    if result["error_ratio"] > MAX_ERROR_RATIO:
        out["reason"] = f"no clear minimum (error ratio {result['error_ratio']}, need <= {MAX_ERROR_RATIO})"
        return out
    start = result["lap_start_video_s"]
    readings = {"running clock": clock_start}
    if split_start is not None:
        readings["sector split graphics"] = split_start
    for name, value in readings.items():
        if abs(value - start) <= AGREE_S:
            out["agrees_with"] = name
    diffs = ", ".join(f"{start - v:+.2f}s from the {k}" for k, v in readings.items())
    out.update(verified=True, reason=f"engine sound puts the lap start at {start:.2f}s ({diffs})")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run", help="run JSON written by polelap.py")
    ap.add_argument("--audio", required=True, help="file whose audio track is in sync with the run's video")
    args = ap.parse_args(argv)

    path = Path(args.run)
    run = json.loads(path.read_text())
    if run.get("kind") != "pole-lap-sync":
        raise SystemExit("audio_sync.py works on runs written by polelap.py")
    tel = run["telemetry"]
    alignment = run["alignment"]
    # Timer readings are fixed by polelap.py; re-running this script starts from them again.
    clock = alignment.get("timer", {}).get("clock_lap_start_video_s", alignment["lap_start_video_s"])
    split = alignment.get("timer", {}).get("split_lap_start_video_s", alignment.get("alternative_lap_start_video_s"))

    lap_t = np.array(tel["lap_t"], dtype=float)
    rpm = np.array([np.nan if v is None else v for v in tel["rpm"]], dtype=float)
    ok = ~np.isnan(rpm) & (lap_t >= 0) & (lap_t <= run["official"]["lap_duration"])
    lap_t, rpm = lap_t[ok], rpm[ok]
    if len(lap_t) < 20:
        raise SystemExit("the run has too few rpm samples inside the lap")

    x = load_audio(args.audio)
    times, L = log_spectrogram(x)
    ref_t = reference_time(lap_t, rpm, clock)
    logp, good = pitch_track(times, L, ref_t)
    print(f"[audio] {len(x) / SAMPLE_RATE:.1f}s of audio, {len(times)} frames, reference at {ref_t:.1f}s", flush=True)
    result = align(times, logp, good, lap_t, rpm, centre=clock)
    v = verdict(result, clock, split)

    estimate = alignment.get("estimate")
    fallback = round(clock + estimate["offset_s"], 3) if estimate else clock
    new = {
        "lap_start_video_s": fallback,
        "basis": "running clock + profile clock_offset" if estimate else "running clock",
        "estimated": True,
        "uncertainty_s": round(2 * estimate["sd_s"], 3) if estimate else None,
        "timer": {"clock_lap_start_video_s": clock, "split_lap_start_video_s": split},
        **({"estimate": estimate} if estimate else {}),
        "audio": {
            "file": Path(args.audio).name,
            "lap_start_video_s": result["lap_start_video_s"],
            "rpm_error_pct": result["rpm_error_pct"],
            "error_ratio": result["error_ratio"],
            "segments_s": result["segments_s"],
            "segment_spread_s": result["segment_spread_s"],
            **v,
        },
        "verified": False,
    }
    if v["verified"]:
        new.update(lap_start_video_s=result["lap_start_video_s"], basis="engine audio vs OpenF1 rpm",
                   estimated=False, uncertainty_s=round(max(STEP_S, result["segment_spread_s"] / 2), 3),
                   verified=True)
    else:
        new["note"] = "Engine sound not conclusive; telemetry placed by the estimate."
    run["alignment"] = new
    start = new["lap_start_video_s"]
    tel["video_t"] = [None if t is None else round(start + t, 3) for t in tel["lap_t"]]
    path.write_text(json.dumps(run, indent=1))

    print(f"[audio] best lap start {result['lap_start_video_s']:.2f}s; thirds {result['segments_s']}; "
          f"median rpm error {result['rpm_error_pct']}%; error ratio {result['error_ratio']}", flush=True)
    print(f"[audio] {'VERIFIED' if v['verified'] else 'not verified'}: {v['reason']}; "
          f"telemetry placed from {start:.2f}s; wrote {path}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
