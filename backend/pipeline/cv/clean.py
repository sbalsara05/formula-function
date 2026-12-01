"""Temporal cleaning of raw per-frame overlay reads. See SPEC.md, "Cleaning".

All arrays are float numpy arrays with NaN for an empty read.
"""

from __future__ import annotations

import numpy as np

MAX_ACCEL_MS2 = 70.0          # about 7 g; F1 peak braking is 5-6 g
OUTLIER_WINDOW_S = 0.2        # neighbours within +/- this are compared
OUTLIER_SLACK_KMH = 3.0       # allowance for OCR rounding and frame timing
MAX_INTERP_GAP_S = 0.5
GEAR_HALF_WINDOW = 2
BAR_HALF_WINDOW = 1


def speed_outlier_tolerance_kmh() -> float:
    # A true reading can sit at most a_max * (half window) away from the median
    # of a symmetric window around it.
    return MAX_ACCEL_MS2 * 3.6 * (OUTLIER_WINDOW_S / 2) + OUTLIER_SLACK_KMH


def reject_speed_outliers(t: np.ndarray, speed: np.ndarray) -> np.ndarray:
    out = speed.copy()
    tol = speed_outlier_tolerance_kmh()
    valid = ~np.isnan(speed)
    lo = np.searchsorted(t, t - OUTLIER_WINDOW_S, side="left")
    hi = np.searchsorted(t, t + OUTLIER_WINDOW_S, side="right")
    for i in np.flatnonzero(valid):
        idx = np.arange(lo[i], hi[i])
        idx = idx[(idx != i) & valid[idx]]
        if len(idx) < 2:
            continue  # not enough context to judge
        if abs(speed[i] - np.median(speed[idx])) > tol:
            out[i] = np.nan
    return out


def interpolate_gaps(t: np.ndarray, values: np.ndarray, max_gap_s: float = MAX_INTERP_GAP_S) -> np.ndarray:
    out = values.copy()
    valid = np.flatnonzero(~np.isnan(values))
    if len(valid) < 2:
        return out
    for a, b in zip(valid[:-1], valid[1:]):
        if b - a > 1 and t[b] - t[a] <= max_gap_s:
            out[a + 1:b] = np.interp(t[a + 1:b], [t[a], t[b]], [values[a], values[b]])
    return out


def rolling_mode(values: np.ndarray, half: int = GEAR_HALF_WINDOW) -> np.ndarray:
    out = np.full_like(values, np.nan)
    n = len(values)
    for i in range(n):
        window = values[max(0, i - half):min(n, i + half + 1)]
        window = window[~np.isnan(window)]
        if len(window) == 0:
            continue
        vals, counts = np.unique(window, return_counts=True)
        best = vals[counts == counts.max()]
        # On a tie keep the frame's own value if it is one of the winners.
        out[i] = values[i] if not np.isnan(values[i]) and values[i] in best else best[0]
    return out


def rolling_median(values: np.ndarray, half: int = BAR_HALF_WINDOW) -> np.ndarray:
    out = np.full_like(values, np.nan)
    n = len(values)
    for i in range(n):
        if np.isnan(values[i]):
            continue
        window = values[max(0, i - half):min(n, i + half + 1)]
        out[i] = np.nanmedian(window)
    return out


def integrate_distance(t: np.ndarray, speed_kmh: np.ndarray) -> np.ndarray:
    """Cumulative distance in metres. Steps where either end has no speed add nothing."""
    v = speed_kmh / 3.6
    step = np.zeros(len(t))
    if len(t) > 1:
        seg = 0.5 * (v[1:] + v[:-1]) * np.diff(t)
        step[1:] = np.where(np.isnan(seg), 0.0, seg)
    dist = np.cumsum(step)
    dist[np.isnan(speed_kmh)] = np.nan
    return dist


def clean(t: np.ndarray, raw: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    out: dict[str, np.ndarray] = {}
    if "speed" in raw:
        speed = reject_speed_outliers(t, raw["speed"])
        out["speed"] = interpolate_gaps(t, speed)
        out["distance"] = integrate_distance(t, out["speed"])
    if "gear" in raw:
        out["gear"] = rolling_mode(raw["gear"])
    for name in ("throttle", "brake"):
        if name in raw:
            out[name] = rolling_median(raw[name])
    return out
