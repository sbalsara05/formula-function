"""Sync a pole-lap video to official timing through its on-screen lap timer.

    python polelap.py --source <file-or-url> --profile f1-yt-pole-lap-2024 --out data/runs/<run-id>.json

The race comes from the video title ("... | 2024 Japanese Grand Prix | ...") unless
--session-key or --year/--meeting is given; the driver is whoever drove the lap
time the video shows (to the millisecond) unless --driver is given.

The video carries no telemetry graphic, only a lap timer. Reading the timer on
every frame says which video frame is which moment of the lap; the sector
splits and final lap time it shows identify the lap in OpenF1. Speed, gear,
throttle, brake and RPM then come from OpenF1 car_data (official timing, not
read from the video), each sample stamped with the video time it belongs to.
See SPEC.md, "Pole-lap videos".
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import cv2
import numpy as np
import pandas as pd

import profiles
import source as video_source
from extract import CV_PIPELINE_VERSION
from overlay import GlyphLibrary, LapTimerReader

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "signature"))
from openf1 import OpenF1Client  # noqa: E402  (shared rate-limited client)

CLOCK_INLIER_S = 0.06      # a timer change point this far from the fitted clock is an outlier
CLOCK_TOLERANCE_S = (-0.04, 0.14)  # a running read is consistent if t - lap_start - value is in this range
SPLIT_MIN_FRAMES = 3       # a split must be read on this many consecutive frames
TIME_MATCH_S = 0.0015      # a split read from the video equals an official time to the millisecond
CAR_DATA_PAD_S = 2.0

THRESHOLDS = {
    "timer_rate_error": ("abs<=", 0.002),        # video plays at real speed (no slow motion)
    "timer_consistency": (">=", 0.98),           # the clock runs without jumps or cuts
    "lap_time_match": ("==", True),              # the video's final time is this OpenF1 lap
    "sector_match": ("==", True),                # every split read equals OpenF1's sector time
    "split_delay_spread_s": ("<=", 0.05),        # every split appears the same time after the clock's line crossing
    "timer_end_gap_s": ("abs<=", 0.3),           # the running clock lasts to the line (and briefly past it)
}


def read_timer(path: str, fps: float, roi: profiles.Roi, reader: LapTimerReader, stride: int = 1):
    """Per frame: (video_t, kind, value) with kind None, "running" or "split"."""
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV could not open {path}")
    rows = []
    idx = 0
    started = time.monotonic()
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if idx % stride == 0:
            res = reader.read_full(roi.crop(frame))
            if res is not None and not (roi.min is not None and res[1] < roi.min) \
                    and not (roi.max is not None and res[1] > roi.max):
                rows.append((idx / fps, res[0], res[1]))
            else:
                rows.append((idx / fps, None, np.nan))
        idx += 1
        if idx % 1000 == 0:
            print(f"  {idx} frames ({idx / max(1e-6, time.monotonic() - started):.0f}/s, "
                  f"{reader.digits.ocr_calls} OCR calls)", flush=True)
    cap.release()
    return rows


def fit_lap_clock(rows: list, frame_s: float) -> dict:
    """Lap start in video time from the running clock.

    The clock shows tenths, truncated, so each new value first appears on the
    frame where the lap time reaches it: video_t - value at those change points
    is the lap start. Change points are only used when the previous frame was
    also a running read, so the first appearance is known to the frame.
    """
    t = np.array([r[0] for r in rows])
    running = np.array([r[1] == "running" for r in rows])
    v = np.array([r[2] for r in rows], dtype=float)
    transient = _rollover_transients(running, v)
    running &= ~transient
    change_t, change_v = [], []
    for i in range(1, len(rows)):
        if running[i] and running[i - 1] and v[i] != v[i - 1]:
            change_t.append(t[i])
            change_v.append(v[i])
    if len(change_t) < 10:
        raise SystemExit(f"only {len(change_t)} timer changes read; check the profile box with calibrate.py")
    change_t, change_v = np.array(change_t), np.array(change_v)
    offsets = change_t - change_v
    centre = float(np.median(offsets))
    inl = np.abs(offsets - centre) <= CLOCK_INLIER_S
    slope, intercept = np.polyfit(change_v[inl], change_t[inl], 1)
    lap_start = float(np.median(offsets[inl]))

    first, last = change_v[inl].min(), change_v[inl].max()
    span = running & (v >= first) & (v <= last)
    resid = t[span] - lap_start - v[span]
    consistent = (resid >= CLOCK_TOLERANCE_S[0]) & (resid <= CLOCK_TOLERANCE_S[1])
    return {
        "lap_start_video_s": round(lap_start, 3),
        # Half a frame of quantisation plus the spread of the change points.
        "uncertainty_s": round(frame_s / 2 + float(np.std(offsets[inl])), 3),
        "rate": round(float(slope), 5),
        "change_points": int(inl.sum()),
        "change_points_rejected": int((~inl).sum()),
        "consistency": round(float(consistent.mean()), 4) if span.any() else 0.0,
        "rollover_frames_dropped": int(transient.sum()),
        "first_running_s": round(float(first), 1),
        "last_running_s": round(float(last), 1),
    }


def _rollover_transients(running: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Frames where the graphic is mid-update and the clock appears to go backwards.

    At a whole-second rollover the broadcast graphic redraws the tenths before
    the seconds for a frame or two (10.9 -> "10.0" -> 11.0). A run of identical
    running reads whose value is below the run before it is such a frame.
    """
    out = np.zeros(len(v), bool)
    idx = np.nonzero(running)[0]
    if len(idx) == 0:
        return out
    runs: list[list[int]] = [[idx[0]]]
    for i in idx[1:]:
        if v[i] == v[runs[-1][-1]] and i == runs[-1][-1] + 1:
            runs[-1].append(i)
        else:
            runs.append([i])
    for prev, cur in zip(runs, runs[1:]):
        if v[cur[0]] < v[prev[0]] and cur[0] - prev[-1] == 1:
            out[cur] = True
    return out


def split_events(rows: list) -> list[dict]:
    """Runs of identical split reads (sector splits, final lap time), in order of appearance."""
    events: list[dict] = []
    for t, kind, value in rows:
        if kind != "split":
            continue
        if events and events[-1]["value"] == value and t - events[-1]["last_video_s"] < 0.5:
            events[-1]["last_video_s"] = t
            events[-1]["frames"] += 1
        else:
            events.append({"value": round(value, 3), "first_video_s": t, "last_video_s": t, "frames": 1})
    return [
        {**e, "first_video_s": round(e["first_video_s"], 3), "last_video_s": round(e["last_video_s"], 3)}
        for e in events if e["frames"] >= SPLIT_MIN_FRAMES
    ]


TITLE_RACE = re.compile(r"\b((?:19|20)\d\d)\s+([^|]*?Grand Prix)\b", re.IGNORECASE)


def _norm(name: str) -> str:
    """Case- and accent-insensitive name ("São Paulo" == "Sao Paulo")."""
    flat = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return " ".join(flat.lower().replace("-", " ").split())


def race_from_title(title: str | None) -> tuple[int, str] | None:
    """(year, "Japanese Grand Prix") from a title like "... | 2024 Japanese Grand Prix | Pirelli"."""
    m = TITLE_RACE.search(title or "")
    return (int(m.group(1)), m.group(2).strip()) if m else None


def find_session(client: OpenF1Client, year: int, meeting: str, session_name: str) -> dict:
    meetings = client.get("meetings", f"year={year}")
    print(f"[polelap] OpenF1: {len(meetings)} meetings in {year}", flush=True)
    match = [m for m in meetings if _norm(m.get("meeting_name", "")) == _norm(meeting)]
    if len(match) != 1:
        names = sorted(m.get("meeting_name", "") for m in meetings)
        raise SystemExit(f"expected one OpenF1 meeting named {meeting!r} in {year}, found {len(match)}; "
                         f"meetings: {names}; pass --session-key")
    rows = client.get("sessions", f"meeting_key={match[0]['meeting_key']}&session_name={quote(session_name)}")
    if len(rows) != 1:
        raise SystemExit(f"expected one {session_name!r} session for {meeting} {year}, found {len(rows)}; "
                         f"pass --session-key")
    return {**rows[0], "meeting_name": match[0].get("meeting_name")}


def find_driver(laps: list[dict], final_time: float | None, sectors: list[float] | None = None) -> int:
    """The car whose timed lap equals the video's final time to the millisecond.

    Identical lap times happen (2024 Canada: Russell and Verstappen both 1:12.000);
    the sector splits shown in the video then decide.
    """
    if final_time is None:
        raise SystemExit("no final lap time read from the video; pass --driver")
    match = [lap for lap in laps if lap.get("lap_duration") and abs(lap["lap_duration"] - final_time) <= TIME_MATCH_S]
    if len({lap["driver_number"] for lap in match}) > 1 and sectors and len(sectors) == 3:
        match = [lap for lap in match
                 if all(lap.get(f"duration_sector_{i}") is not None
                        and abs(lap[f"duration_sector_{i}"] - s) <= TIME_MATCH_S for i, s in zip((1, 2, 3), sectors))]
    cars = sorted({lap["driver_number"] for lap in match})
    if len(cars) != 1:
        raise SystemExit(f"{len(cars)} cars set a {final_time:.3f}s lap with these sector times in this session "
                         f"({cars}); pass --driver")
    return int(cars[0])


def pick_lap(laps: list[dict], final_time: float | None, lap_number: int | None) -> dict:
    timed = [lap for lap in laps if lap.get("lap_duration") and lap.get("date_start")]
    if lap_number is not None:
        match = [lap for lap in timed if lap["lap_number"] == lap_number]
        if not match:
            raise SystemExit(f"OpenF1 has no timed lap {lap_number} for this driver")
        return match[0]
    if final_time is not None:
        match = [lap for lap in timed if abs(lap["lap_duration"] - final_time) <= TIME_MATCH_S]
        if len(match) == 1:
            return match[0]
        print(f"[polelap] {len(match)} OpenF1 laps match the video's final time {final_time:.3f}", flush=True)
    if not timed:
        raise SystemExit("OpenF1 has no timed laps for this driver")
    print("[polelap] falling back to the driver's fastest lap; lap_time_match will report whether it fits",
          flush=True)
    return min(timed, key=lambda lap: lap["lap_duration"])


def fetch_car_data(client: OpenF1Client, session_key: int, driver: int, lap: dict) -> pd.DataFrame:
    start = pd.Timestamp(lap["date_start"])
    a = (start - timedelta(seconds=CAR_DATA_PAD_S)).isoformat()
    b = (start + timedelta(seconds=lap["lap_duration"] + CAR_DATA_PAD_S)).isoformat()
    rows = client.get("car_data", f"session_key={session_key}&driver_number={driver}&date>={a}&date<={b}")
    if not rows:
        raise SystemExit("OpenF1 returned no car data for the lap")
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"], format="ISO8601")
    df = df.sort_values("date").reset_index(drop=True)
    df["lap_t"] = (df["date"] - start).dt.total_seconds()
    expected = (lap["lap_duration"] + 2 * CAR_DATA_PAD_S) * 3.7
    print(f"[polelap] OpenF1 car_data: {len(df)} samples fetched (about {expected:.0f} expected at 3.7 Hz)",
          flush=True)
    return df


def check_splits(events: list[dict], clock: dict, lap: dict) -> dict:
    """Compare the splits read from the video with OpenF1's sector and lap times."""
    sectors = [lap.get(f"duration_sector_{i}") for i in (1, 2, 3)]
    duration = float(lap["lap_duration"])
    out: dict = {"video_splits": [e["value"] for e in events]}
    final = events[-1]["value"] if events else None
    out["lap_time_match"] = final is not None and abs(final - duration) <= TIME_MATCH_S
    sector_events = events[:-1] if events else []
    if len(sector_events) == 3 and all(s is not None for s in sectors):
        out["sector_match"] = all(abs(e["value"] - s) <= TIME_MATCH_S for e, s in zip(sector_events, sectors))
        # How long after the clock's line crossing (lap start + elapsed time) each split appears.
        elapsed = np.cumsum(sectors)
        delays = [e["first_video_s"] - (clock["lap_start_video_s"] + x) for e, x in zip(sector_events, elapsed)]
        out["split_delays_s"] = [round(float(x), 3) for x in delays]
        out["split_delay_s"] = round(float(np.mean(delays)), 3)
        out["split_delay_spread_s"] = round(float(np.ptp(delays)), 3)
    else:
        out["sector_match"] = False
        out["split_delays_s"] = None
        out["split_delay_s"] = None
        out["split_delay_spread_s"] = None
    return out


def initial_alignment(clock: dict, split_check: dict, profile: profiles.Profile) -> dict:
    """Where telemetry goes before (or without) an engine-sound check.

    With a measured clock offset in the profile: clock + mean offset, uncertainty 2 sd,
    marked estimated. Without one: the running clock, uncertainty unknown.
    """
    c = clock["lap_start_video_s"]
    timer = {"clock_lap_start_video_s": c,
             "split_lap_start_video_s": round(c + split_check["split_delay_s"], 3)
             if split_check["split_delay_s"] is not None else None}
    out = {"timer": timer, "verified": False,
           "note": "Not checked against the car itself: run audio_sync.py with the video's audio track."}
    off = profile.clock_offset
    if off:
        out.update(lap_start_video_s=round(c + off["mean_s"], 3), basis="running clock + profile clock_offset",
                   estimated=True, uncertainty_s=round(2 * off["sd_s"], 3),
                   estimate={"offset_s": off["mean_s"], "sd_s": off["sd_s"], "n": off["n"]})
    else:
        out.update(lap_start_video_s=c, basis="running clock", estimated=True, uncertainty_s=None)
    return out


def evaluate(values: dict) -> dict:
    passed = {}
    for key, (op, limit) in THRESHOLDS.items():
        v = values.get(key)
        if v is None:
            passed[key] = False
        elif op == "==":
            passed[key] = v == limit
        elif op == "<=":
            passed[key] = v <= limit
        elif op == ">=":
            passed[key] = v >= limit
        else:
            passed[key] = abs(v) <= limit
    return passed


def _col(df: pd.DataFrame, name: str, digits: int = 1) -> list:
    if name not in df:
        return [None] * len(df)
    if digits == 0:
        return [None if pd.isna(x) else int(round(float(x))) for x in df[name]]
    return [None if pd.isna(x) else round(float(x), digits) for x in df[name]]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", required=True, help="local video file or URL (downloaded with yt-dlp)")
    ap.add_argument("--profile", required=True, help="profile with a 'laptime' roi")
    ap.add_argument("--driver", type=int, help="car number (default: the car that set the video's lap time)")
    ap.add_argument("--session-key", type=int, help="OpenF1 session key (default: race from the video title)")
    ap.add_argument("--year", type=int)
    ap.add_argument("--meeting", help="OpenF1 meeting_name, e.g. 'Japanese Grand Prix'")
    ap.add_argument("--session", default="Qualifying", help="OpenF1 session_name (default Qualifying)")
    ap.add_argument("--lap", type=int, help="lap number; default: the lap whose time matches the video")
    ap.add_argument("--out", required=True)
    ap.add_argument("--source-url", help="public URL of the video, recorded in the run when --source is a local file")
    ap.add_argument("--allow-uncalibrated", action="store_true")
    args = ap.parse_args(argv)

    profile = profiles.load(args.profile)
    if "laptime" not in profile.rois:
        ap.error(f"profile {profile.name} has no 'laptime' roi")
    if not profile.calibrated and not args.allow_uncalibrated:
        print(f"Profile {profile.name} is not calibrated (see calibrate.py), or pass --allow-uncalibrated.",
              file=sys.stderr)
        return 2
    if (args.year is None) != (args.meeting is None):
        ap.error("give --year and --meeting together")

    src = video_source.resolve(args.source)
    print(f"[polelap] {src.title} · {src.width}x{src.height} @ {src.fps} fps · {src.duration_s:.1f}s", flush=True)
    glyphs = GlyphLibrary.load(profile.glyphs_path) if profile.glyphs_path else GlyphLibrary()
    reader = LapTimerReader(glyphs)
    started = time.monotonic()
    rows = read_timer(src.path, src.fps, profile.rois["laptime"], reader)
    clock = fit_lap_clock(rows, 1 / src.fps)
    events = split_events(rows)
    print(f"[polelap] lap starts {clock['lap_start_video_s']:.3f}s into the video "
          f"(rate {clock['rate']}, consistency {clock['consistency']:.1%}); "
          f"splits read: {[e['value'] for e in events]}", flush=True)

    client = OpenF1Client()
    if args.session_key is not None:
        session = {"session_key": args.session_key}
    else:
        race = (args.year, args.meeting) if args.year is not None else race_from_title(src.title)
        if race is None:
            raise SystemExit(f"cannot tell the race from the title {src.title!r}; pass --year and --meeting "
                             f"or --session-key")
        session = find_session(client, race[0], race[1], args.session)
    session_key = int(session["session_key"])
    final_time = events[-1]["value"] if events else None
    driver = args.driver
    if driver is None:
        all_laps = client.get("laps", f"session_key={session_key}")
        print(f"[polelap] OpenF1 session {session_key}: {len(all_laps)} laps for all cars", flush=True)
        sectors = [e["value"] for e in events[:-1]] if len(events) == 4 else None
        driver = find_driver(all_laps, final_time, sectors)
        laps = [lap for lap in all_laps if lap["driver_number"] == driver]
        print(f"[polelap] the video's {final_time:.3f}s lap was set by car {driver}", flush=True)
    else:
        laps = client.get("laps", f"session_key={session_key}&driver_number={driver}")
        print(f"[polelap] OpenF1 session {session_key}: {len(laps)} laps for car {driver}", flush=True)
    lap = pick_lap(laps, final_time, args.lap)
    duration = float(lap["lap_duration"])
    car = fetch_car_data(client, session_key, driver, lap)

    split_check = check_splits(events, clock, lap)
    values = {
        "timer_rate_error": round(clock["rate"] - 1.0, 5),
        "timer_consistency": clock["consistency"],
        "lap_time_match": split_check["lap_time_match"],
        "sector_match": split_check["sector_match"],
        "split_delay_spread_s": split_check["split_delay_spread_s"],
        "timer_end_gap_s": round(duration - clock["last_running_s"], 3),
    }
    passed = evaluate(values)

    alignment = initial_alignment(clock, split_check, profile)
    car["video_t"] = alignment["lap_start_video_s"] + car["lap_t"]
    car = car[(car["video_t"] >= 0) & (car["video_t"] <= src.duration_s)].reset_index(drop=True)
    run = {
        "cv_pipeline_version": CV_PIPELINE_VERSION,
        "kind": "pole-lap-sync",
        "processing_date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": {**src.to_dict(), **({"url": args.source_url} if args.source_url else {})},
        "profile": {"name": profile.name, "calibrated": profile.calibrated,
                    "glyphs": profile.glyphs_path.name if profile.glyphs_path else None},
        "frames_analyzed": len(rows),
        "lap_clock": clock,
        "video_splits": events,
        "official": {
            "provider": "openf1",
            "session_key": session_key,
            "session": {k: session.get(k) for k in ("year", "meeting_name", "country_name", "circuit_short_name",
                                                    "session_name", "date_start") if k in session},
            "driver_number": driver,
            "lap_number": lap["lap_number"],
            "lap_date_start": lap["date_start"],
            "lap_duration": duration,
            "sectors": [lap.get(f"duration_sector_{i}") for i in (1, 2, 3)],
        },
        "checks": {"values": values, "split_delays_s": split_check["split_delays_s"],
                   "passed": passed, "all_passed": all(passed.values())},
        # The running clock and the split graphics disagree by a constant delay. Both are
        # drawn by the broadcaster, so the timer alone cannot say which one marks the
        # car's real line crossing; telemetry is stamped with the clock's lap start.
        "alignment": alignment,
        "telemetry": {
            "source": "OpenF1 car_data: official timing, not read from the video",
            "note": "about 3.7 Hz; video_t = alignment.lap_start_video_s + lap_t",
            "lap_t": _col(car, "lap_t", 3),
            "video_t": _col(car, "video_t", 3),
            "speed_kmh": _col(car, "speed", 0),
            "gear": _col(car, "n_gear", 0),
            "throttle": _col(car, "throttle", 0),
            "brake": _col(car, "brake", 0),
            "rpm": _col(car, "rpm", 0),
            "drs": _col(car, "drs", 0),
        },
        "processing_time_s": round(time.monotonic() - started, 2),
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(run, indent=1))

    print(f"[polelap] OpenF1 lap {lap['lap_number']}: {duration:.3f}s, sectors {run['official']['sectors']}",
          flush=True)
    for key in THRESHOLDS:
        print(f"  {key:<26} {str(values[key]):>10}  {'PASS' if passed[key] else 'FAIL'}", flush=True)
    a = run["alignment"]
    print(f"[polelap] placed from {a['lap_start_video_s']:.3f}s ({a['basis']}, estimated"
          f"{', +/-' + format(a['uncertainty_s'], '.2f') + 's' if a['uncertainty_s'] else ''}); clock "
          f"{clock['lap_start_video_s']:.3f}s, split graphics {a['timer']['split_lap_start_video_s']}s", flush=True)
    print(f"[polelap] {'all checks passed' if run['checks']['all_passed'] else 'some checks failed'}; "
          f"{len(car)} telemetry samples; wrote {out}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
