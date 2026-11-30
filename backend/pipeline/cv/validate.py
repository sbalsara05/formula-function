"""Compare a CV run with OpenF1 car data for the same driver and lap (2023 onwards).

    python validate.py data/runs/<run-id>.json --session-key 9496 --driver 1 --lap 22

Writes a `validation` block into the run file and prints the metrics.
See SPEC.md, "Validation against OpenF1".
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "signature"))
from openf1 import OpenF1Client  # noqa: E402  (shared rate-limited client)

PAD_S = 10.0
COARSE_STEP_S = 0.1
FINE_STEP_S = 0.01
MAX_GAP_TO_SAMPLE_S = 0.1
MIN_OVERLAP = 0.5
THROTTLE_LAG_RANGE_S = 1.0

THRESHOLDS = {
    "speed_mae_kmh": ("<=", 3.0),
    "speed_bias_kmh": ("abs<=", 2.0),
    "gear_agreement": (">=", 0.95),
    "throttle_mae": ("<=", 8.0),
    "brake_agreement": (">=", 0.90),
    "coverage": (">=", 0.90),
}


def _array(values: list) -> np.ndarray:
    return np.array([np.nan if v is None else v for v in values], dtype=float)


def sample_at(cv_t: np.ndarray, cv_v: np.ndarray, query: np.ndarray, nearest: bool = False) -> np.ndarray:
    """Values of a CV series at `query` times; NaN where no CV value is within 0.1 s."""
    ok = ~np.isnan(cv_v)
    t, v = cv_t[ok], cv_v[ok]
    out = np.full(len(query), np.nan)
    if len(t) == 0:
        return out
    pos = np.searchsorted(t, query)
    left = np.clip(pos - 1, 0, len(t) - 1)
    right = np.clip(pos, 0, len(t) - 1)
    d_left = np.abs(query - t[left])
    d_right = np.abs(t[right] - query)
    near = np.minimum(d_left, d_right) <= MAX_GAP_TO_SAMPLE_S
    inside = (query >= t[0]) & (query <= t[-1])
    if nearest:
        pick = np.where(d_left <= d_right, left, right)
        vals = v[pick]
    else:
        vals = np.interp(query, t, v)
    use = near & (inside | nearest)
    out[use] = vals[use]
    return out


def _speed_mae(cv_t, cv_speed, ref_t, ref_speed, offset) -> tuple[float, float]:
    s = sample_at(cv_t, cv_speed, ref_t + offset)
    ok = ~np.isnan(s)
    if ok.mean() < MIN_OVERLAP:
        return np.inf, float(ok.mean())
    return float(np.mean(np.abs(s[ok] - ref_speed[ok]))), float(ok.mean())


def align(cv_t: np.ndarray, cv_speed: np.ndarray, ref_t: np.ndarray, ref_speed: np.ndarray) -> float:
    """Offset o (seconds) so that CV time = reference time + o minimises speed error.

    Coarse search over every offset where at least half the lap overlaps the
    clip, then a fine search around the best coarse offset.
    """
    span = ref_t[-1] - ref_t[0]
    lo = cv_t[0] - ref_t[0] - span * (1 - MIN_OVERLAP)
    hi = cv_t[-1] - ref_t[-1] + span * (1 - MIN_OVERLAP)
    if hi < lo:
        lo, hi = hi, lo
    best, best_err = None, np.inf
    for o in np.arange(lo, hi + COARSE_STEP_S, COARSE_STEP_S):
        err, _ = _speed_mae(cv_t, cv_speed, ref_t, ref_speed, o)
        if err < best_err:
            best, best_err = o, err
    if best is None:
        raise ValueError("the clip and the lap never overlap by at least half the lap")
    for o in np.arange(best - 2 * COARSE_STEP_S, best + 2 * COARSE_STEP_S + FINE_STEP_S, FINE_STEP_S):
        err, _ = _speed_mae(cv_t, cv_speed, ref_t, ref_speed, o)
        if err < best_err:
            best, best_err = o, err
    return float(best)


def metrics(cv: dict[str, np.ndarray], ref: pd.DataFrame, offset: float) -> dict:
    q = ref["t"].to_numpy() + offset
    speed = sample_at(cv["t"], cv["speed"], q)
    out: dict = {}
    ok = ~np.isnan(speed)
    out["coverage"] = round(float(ok.mean()), 4)
    diff = speed[ok] - ref["speed"].to_numpy()[ok]
    out["speed_mae_kmh"] = round(float(np.mean(np.abs(diff))), 2) if ok.any() else None
    out["speed_bias_kmh"] = round(float(np.mean(diff)), 2) if ok.any() else None
    out["speed_p95_abs_kmh"] = round(float(np.percentile(np.abs(diff), 95)), 2) if ok.any() else None

    if "gear" in cv:
        gear = sample_at(cv["t"], cv["gear"], q, nearest=True)
        g = ~np.isnan(gear)
        out["gear_agreement"] = round(float(np.mean(gear[g] == ref["n_gear"].to_numpy()[g])), 4) if g.any() else None

    ref_throttle = np.clip(ref["throttle"].to_numpy(dtype=float), 0, 100)
    if "throttle" in cv:
        thr = sample_at(cv["t"], cv["throttle"], q)
        k = ~np.isnan(thr)
        out["throttle_mae"] = round(float(np.mean(np.abs(thr[k] - ref_throttle[k]))), 2) if k.any() else None
        best_lag, best_err = 0.0, np.inf
        for lag in np.arange(-THROTTLE_LAG_RANGE_S, THROTTLE_LAG_RANGE_S + 1e-9, 0.02):
            s = sample_at(cv["t"], cv["throttle"], q + lag)
            m = ~np.isnan(s)
            if m.mean() < MIN_OVERLAP:
                continue
            err = float(np.mean(np.abs(s[m] - ref_throttle[m])))
            if err < best_err:
                best_lag, best_err = float(lag), err
        out["throttle_lag_s"] = round(best_lag, 2)

    if "brake" in cv:
        brk = sample_at(cv["t"], cv["brake"], q)
        b = ~np.isnan(brk)
        ref_on = ref["brake"].to_numpy(dtype=float) > 0
        out["brake_agreement"] = round(float(np.mean((brk[b] > 10) == ref_on[b])), 4) if b.any() else None

    passed = {}
    for key, (op, limit) in THRESHOLDS.items():
        v = out.get(key)
        if v is None:
            continue
        passed[key] = bool(v <= limit if op == "<=" else v >= limit if op == ">=" else abs(v) <= limit)
    out["passed"] = passed
    out["all_passed"] = bool(passed) and all(passed.values())
    return out


def fetch_reference(client: OpenF1Client, session_key: int, driver: int, lap: int) -> tuple[pd.DataFrame, dict]:
    laps = client.get("laps", f"session_key={session_key}&driver_number={driver}&lap_number={lap}")
    if not laps or not laps[0].get("date_start") or not laps[0].get("lap_duration"):
        raise SystemExit(f"OpenF1 has no timed lap {lap} for driver {driver} in session {session_key}")
    lap_row = laps[0]
    start = pd.Timestamp(lap_row["date_start"])
    duration = float(lap_row["lap_duration"])
    a = (start - timedelta(seconds=PAD_S)).isoformat()
    b = (start + timedelta(seconds=duration + PAD_S)).isoformat()
    rows = client.get("car_data", f"session_key={session_key}&driver_number={driver}&date>={a}&date<={b}")
    if not rows:
        raise SystemExit("OpenF1 returned no car data for that window")
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"], format="ISO8601")
    df = df.sort_values("date").reset_index(drop=True)
    df["t"] = (df["date"] - start).dt.total_seconds()
    print(f"[validate] OpenF1: lap {lap} {duration:.3f}s, {len(df)} car samples fetched", flush=True)
    return df, lap_row


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run", help="run JSON written by extract.py")
    ap.add_argument("--session-key", type=int, required=True)
    ap.add_argument("--driver", type=int, required=True, help="car number")
    ap.add_argument("--lap", type=int, required=True)
    args = ap.parse_args(argv)

    path = Path(args.run)
    run = json.loads(path.read_text())
    s = run["samples"]
    cv = {"t": _array(s["t"]), "speed": _array(s["speed_kmh"])}
    for key in ("gear", "throttle", "brake"):
        if key in s:
            cv[key] = _array(s[key])
    if np.all(np.isnan(cv["speed"])):
        raise SystemExit("the run has no speed values to align on")

    ref_all, lap_row = fetch_reference(OpenF1Client(), args.session_key, args.driver, args.lap)
    duration = float(lap_row["lap_duration"])
    ref = ref_all[(ref_all["t"] >= 0) & (ref_all["t"] <= duration)].reset_index(drop=True)

    offset = align(cv["t"], cv["speed"], ref["t"].to_numpy(), ref["speed"].to_numpy(dtype=float))
    result = metrics(cv, ref, offset)
    result.update({
        "openf1": {"session_key": args.session_key, "driver_number": args.driver, "lap_number": args.lap,
                   "lap_date_start": lap_row["date_start"], "lap_duration": duration, "samples": int(len(ref))},
        # CV time (seconds from the analysed window's start) at which the timed lap starts.
        "lap_start_in_window_s": round(offset, 3),
    })
    run["validation"] = result
    path.write_text(json.dumps(run, indent=1))

    print(f"[validate] lap starts {offset:.2f}s into the analysed window", flush=True)
    for key in THRESHOLDS:
        if key in result and result[key] is not None:
            mark = "PASS" if result["passed"].get(key) else "FAIL"
            print(f"  {key:<16} {result[key]:>8}  {mark}", flush=True)
    if "throttle_lag_s" in result:
        print(f"  throttle_lag_s   {result['throttle_lag_s']:>8}", flush=True)
    print(f"[validate] {'all thresholds passed' if result['all_passed'] else 'some thresholds failed'}; wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
