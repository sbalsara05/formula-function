"""Export synced pole-lap runs as data for the driver lap pages and lap pickers.

    python export_lap.py --all --seasons 2026   # synced runs + each driver's best quali lap per 2026 event
    python export_lap.py data/runs/2024-japanese-pole.json --out /tmp/lap.json   # one lap, for checking

--all writes analyses/<driver slug>.json ({lap id: LapAnalysis}, loaded on demand by the lap
page through the generated index.ts) and pickers.json ({driver slug: lap picker data}).
Synced runs (data/runs/*-pole.json) carry their video; --seasons adds data-only laps
(official timing, no video) for every site driver's best lap in each qualifying session. Lap ids are <driver code>-<circuit>-<year>-q,
e.g. ver-suzuka-2024-q; driver slugs are the site's (frontend/src/data/series-config.ts).

Everything on the page comes from official timing except the narrative, which
is an editorial placeholder (EDITING_PROTOCOL.md):
- lap and sector times, field and teammate comparisons: OpenF1 /laps (all cars)
- speed, throttle, brake, gear traces and top speed: the run's OpenF1 car_data
- racing line and the moving dot: OpenF1 /location (official car positions), turned to the
  circuit's official map orientation (MultiViewer circuit `rotation`)
- conditions: the tyre compound of the lap's stint (OpenF1 /stints)
- comparisons exclude laps deleted by race control (OpenF1 /race_control), as the signature pipeline does
- video: the run's YouTube URL and lap start (a link out; F1 blocks embedding)
Field names follow LapAnalysis in frontend/src/lib/types.ts.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import requests

HERE = Path(__file__).resolve().parent
SITE_DIR = HERE.parents[2] / "frontend" / "src" / "data" / "generated" / "laps"
SERIES_CONFIG = HERE.parents[2] / "frontend" / "src" / "data" / "series-config.ts"
GRID = HERE.parents[2] / "frontend" / "src" / "data" / "f1-current-grid.ts"
VENUES_TS = HERE.parents[2] / "frontend" / "src" / "data" / "mock" / "venues.ts"


def site_driver_slugs() -> set[str]:
    """Driver slugs with a page on the site: CURRENT_F1_DRIVERS in f1-current-grid.ts plus series-config.ts."""
    slugs = set(re.findall(r"slug: '([a-z0-9-]+)'", SERIES_CONFIG.read_text())) if SERIES_CONFIG.exists() else set()
    if GRID.exists():
        text = GRID.read_text()
        block = text[text.index("CURRENT_F1_DRIVERS"):] if "CURRENT_F1_DRIVERS" in text else ""
        aliases = dict(re.findall(r"(\w+): '([a-z-]+)'", text[text.index("DRIVER_GRID_SLUG"):].split("}")[0])) \
            if "DRIVER_GRID_SLUG" in text else {}
        for var in re.findall(r"driver\((\w+?)(?:F1)?\s*,", block):
            slugs.add(aliases.get(var, aliases.get(f"max_{var}", var)).replace("_", "-"))
    return slugs


def site_venue_outlines() -> set[str]:
    """Venue slugs that have a track outline on the venues page (VENUE_TRACK_PATHS)."""
    if not VENUES_TS.exists():
        return set()
    text = VENUES_TS.read_text()
    block = text[text.index("export const VENUE_TRACK_PATHS"):].split("};")[0]
    return set(re.findall(r'^\s+"?([a-z-]+)"?:', block, re.M))


SITE_SLUGS = site_driver_slugs()
SITE_VENUE_OUTLINES = site_venue_outlines()
sys.path.insert(0, str(HERE.parent / "signature"))
from openf1 import OpenF1Client  # noqa: E402
from ingest import deleted_laps  # noqa: E402  (same track-limits handling as the signature pipeline)

MAP_W, MAP_H, MAP_PAD = 400, 225, 14    # racing-line SVG box (the page draws it in 400x225 and 400x300)
TRACE_W, TRACE_TOP, TRACE_BASE = 800, 5, 42  # telemetry SVG box is 800x50, baseline at y=42
SPEED_COLOURS = ["#378ADD", "#5FB87C", "#FFD700", "#FF1E56"]  # slow -> fast, as the page's legend
FULL_THROTTLE = 98


def fmt_lap(seconds: float, digits: int = 3) -> str:
    m, s = divmod(seconds, 60)
    return f"{int(m)}:{s:0{3 + digits}.{digits}f}" if m else f"{s:.{digits}f}"


_CACHE: dict[tuple[str, str], list[dict]] = {}
CACHED = {"laps", "drivers", "race_control", "sessions", "stints", "meetings"}


def fetch(client: OpenF1Client, endpoint: str, query: str) -> list[dict]:
    """OpenF1 GET; session-level lookups are cached so each session is fetched once."""
    key = (endpoint, query)
    if endpoint in CACHED and key in _CACHE:
        return _CACHE[key]
    rows = client.get(endpoint, query)
    print(f"[export] OpenF1 /{endpoint}: {len(rows)} rows", flush=True)
    if endpoint in CACHED:
        _CACHE[key] = rows
    return rows


def path_d(xs, ys) -> str:
    return "M" + " L".join(f"{x:.1f} {y:.1f}" for x, y in zip(xs, ys))


def trace_path(t: np.ndarray, v: np.ndarray, lap_s: float, lo: float, hi: float, step: bool = False) -> str:
    x = t / lap_s * TRACE_W
    y = TRACE_BASE - (np.clip(v, lo, hi) - lo) / (hi - lo) * (TRACE_BASE - TRACE_TOP)
    if not step:
        return path_d(x, y)
    pts = [f"M{x[0]:.1f} {y[0]:.1f}"]
    for i in range(1, len(x)):
        pts.append(f"L{x[i]:.1f} {y[i - 1]:.1f} L{x[i]:.1f} {y[i]:.1f}")
    return " ".join(pts)


_ROTATIONS: dict[tuple, float] = {}
CIRCUIT_DIR = HERE / "data" / "circuits"  # cached MultiViewer circuit files (git-ignored)
CORNER_NAMES_FILE = HERE / "corner_names.json"  # sourced corner names per circuit key
CORNER_MAX_DIST = 600.0  # timing units (decimetres): farther than 60 m from the corner point = not matched


def circuit_info(session: dict) -> dict:
    """MultiViewer circuit file for the session's circuit and year (rotation, numbered corners),
    cached on disk. {} if unavailable (new circuits are often missing)."""
    key, year = session.get("circuit_key"), session.get("year")
    if key is None or year is None:
        return {}
    path = CIRCUIT_DIR / f"{key}-{year}.json"
    if not path.exists():
        CIRCUIT_DIR.mkdir(parents=True, exist_ok=True)
        try:
            resp = requests.get(f"https://api.multiviewer.app/api/v1/circuits/{key}/{year}",
                                headers={"User-Agent": "formula-function-cv-pipeline/0.2"}, timeout=30)
            path.write_text(resp.text if resp.ok else json.dumps({"error": resp.status_code}))
        except requests.RequestException as exc:
            print(f"[export] circuit data unavailable for circuit {key}: {exc}", flush=True)
            return {}
    data = json.loads(path.read_text())
    return {} if "error" in data else data


def corner_markers(x: np.ndarray, y: np.ndarray, lap_t: np.ndarray, lap_s: float,
                   circuit: dict, names: dict) -> list[dict]:
    """When the car passes each numbered corner: [{pct, turn, name?}] in lap order.

    Each corner is matched to the car's nearest position sample, searching forward from the
    previous corner so crossover circuits (Suzuka) cannot jump branches. Corners the car never
    passes within CORNER_MAX_DIST are left out. Names come from corner_names.json (sourced);
    a corner without one shows its number only."""
    out, start = [], 0
    for c in circuit.get("corners") or []:
        turn = f"{c['number']}{c.get('letter') or ''}"
        pos = c.get("trackPosition") or {}
        if "x" not in pos or start >= len(x):
            continue
        d = np.hypot(x[start:] - pos["x"], y[start:] - pos["y"])
        i = int(np.argmin(d))
        if d[i] > CORNER_MAX_DIST:
            continue
        idx = start + i
        marker = {"pct": round(float(lap_t[idx] / lap_s * 100), 2), "turn": turn}
        if names.get(turn, {}).get("name"):
            marker["name"] = names[turn]["name"]
        out.append(marker)
        start = idx
    return out


def corner_names(circuit_key) -> dict:
    if not CORNER_NAMES_FILE.exists():
        return {}
    return json.loads(CORNER_NAMES_FILE.read_text()).get(str(circuit_key), {}).get("corners", {})


def circuit_rotation(session: dict) -> float:
    """Degrees to rotate a circuit's timing coordinates to its official map orientation.

    From the MultiViewer circuit API (the source FastF1 uses for this, and the one the
    signature pipeline already reads corner labels from). 0 if unavailable.
    """
    key, year = session.get("circuit_key"), session.get("year")
    if key is None or year is None:
        return 0.0
    if (key, year) in _ROTATIONS:
        return _ROTATIONS[(key, year)]
    info = circuit_info(session)
    if not info:  # orientation is cosmetic; keep the raw orientation
        print(f"[export] circuit rotation unavailable for circuit {key} ({year})", flush=True)
        _ROTATIONS[(key, year)] = 0.0
        return 0.0
    rotation = float(info.get("rotation") or 0.0)
    print(f"[export] circuit {key} rotated {rotation:.0f} degrees to its official orientation", flush=True)
    _ROTATIONS[(key, year)] = rotation
    return rotation


def phase_starts(race_control: list[dict]) -> list[tuple[int, pd.Timestamp]]:
    """(qualifying phase, start time) for Q1, Q2 and Q3.

    Each part ends with one SESSION FINISHED (chequered flag); red flags post SESSION ABORTED
    and restarts post another SESSION STARTED, and Q1's messages can lack qualifying_phase
    (2026 Melbourne). So Q2 starts at the first SESSION FINISHED and Q3 at the second. Without
    two of them, fall back to SESSION STARTED messages that carry a phase.
    """
    finishes = sorted(pd.Timestamp(m["date"]) for m in race_control
                      if (m.get("message") or "").upper() == "SESSION FINISHED")
    if len(finishes) >= 2:
        return [(1, pd.Timestamp("1970-01-01", tz="UTC")), (2, finishes[0]), (3, finishes[1])]
    out = [(int(m["qualifying_phase"]), pd.Timestamp(m["date"])) for m in race_control
           if m.get("qualifying_phase") and (m.get("message") or "").upper() == "SESSION STARTED"]
    first = {}
    for phase, t in sorted(out, key=lambda x: x[1]):
        first.setdefault(phase, t)  # a red-flag restart does not start a new part
    return sorted(first.items(), key=lambda x: x[1])


def phase_of(lap: dict, starts: list[tuple[int, pd.Timestamp]]) -> int | None:
    """The qualifying phase a lap started in (None outside qualifying or without phase data)."""
    if not starts or not lap.get("date_start"):
        return None
    t = pd.Timestamp(lap["date_start"])
    current = None
    for phase, t0 in starts:
        if t >= t0:
            current = phase
    return current


# A timed lap slower than this multiple of the fastest lap in its part of qualifying is an
# out-lap, cool-down, aborted or red-flag lap, not a qualifying attempt (2026 Singapore: a
# 3-minute lap was the only time one car set). Per part, so a wet Q1 is not judged by a dry Q3.
FLYING_LAP_FACTOR = 1.25


def flying_laps(laps: list[dict], starts: list[tuple[int, pd.Timestamp]]) -> list[dict]:
    """Timed laps that were real attempts: not pit-out laps, and within FLYING_LAP_FACTOR of the
    fastest lap in the same part of qualifying. Deleted laps must already be removed."""
    timed = [l for l in laps if l.get("lap_duration") and not l.get("is_pit_out_lap")]
    fastest: dict = {}
    for l in timed:
        p = phase_of(l, starts)
        fastest[p] = min(fastest.get(p, np.inf), l["lap_duration"])
    return [l for l in timed if l["lap_duration"] <= fastest[phase_of(l, starts)] * FLYING_LAP_FACTOR]


def manifest_title(url: str | None) -> str | None:
    """The video's title as listed in manifests/ (runs made from local files carry the file name)."""
    for manifest in (HERE / "manifests").glob("*.json"):
        for v in json.loads(manifest.read_text()).get("videos", []):
            if v["url"] == url:
                return v["title"]
    return None


def slugify(text: str) -> str:
    flat = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", flat).strip("-")


def dial_samples(tel: dict, lap_s: float) -> list[list]:
    """Compact car-data readings for the lap: [t, km/h, throttle %, brake 0/1, gear, rpm, drs].
    Readings missing speed, throttle, brake or gear are dropped; missing rpm or DRS become 0."""
    out = []
    keys = ("speed_kmh", "throttle", "brake", "gear")
    n = len(tel["lap_t"])
    rpm, drs = tel.get("rpm") or [None] * n, tel.get("drs") or [None] * n
    for i, t in enumerate(tel["lap_t"]):
        if t is None or not 0 <= t <= lap_s or any(tel[k][i] is None for k in keys):
            continue
        out.append([round(float(t), 2), int(round(tel["speed_kmh"][i])),
                    int(round(min(max(tel["throttle"][i], 0), 100))), 1 if tel["brake"][i] > 0 else 0,
                    int(tel["gear"][i]), int(round(rpm[i] or 0)), int(drs[i] or 0)])
    return out


def build(run: dict, client: OpenF1Client, lap_id: str | None = None) -> tuple[dict, dict]:
    """(LapAnalysis, picker summary) for one lap: a synced run, or official data only (no video)."""
    off, al, tel = run["official"], run.get("alignment"), run["telemetry"]
    has_video = bool(al) and bool((run.get("source") or {}).get("url"))
    session_key, driver, lap_no = off["session_key"], off["driver_number"], off["lap_number"]
    lap_s = float(off["lap_duration"])

    # Car data from the run, limited to the lap.
    car = pd.DataFrame({k: tel[k] for k in ("lap_t", "speed_kmh", "gear", "throttle", "brake")}).dropna()
    car = car[(car.lap_t >= 0) & (car.lap_t <= lap_s)].reset_index(drop=True)
    t = car.lap_t.to_numpy(float)
    speed = car.speed_kmh.to_numpy(float)
    throttle = np.clip(car.throttle.to_numpy(float), 0, 100)
    brake = car.brake.to_numpy(float) > 0
    gear = car.gear.to_numpy(float)

    laps = fetch(client, "laps", f"session_key={session_key}")
    drivers = fetch(client, "drivers", f"session_key={session_key}")
    race_control = fetch(client, "race_control", f"session_key={session_key}")
    stints = [st for st in fetch(client, "stints", f"session_key={session_key}") if st.get("driver_number") == driver]
    sessions = fetch(client, "sessions", f"session_key={session_key}")
    me = next(l for l in laps if l["driver_number"] == driver and l["lap_number"] == lap_no)
    # Laps deleted by race control (track limits) still carry a time in OpenF1; they must not
    # count as the session's fastest, a sector best or a teammate's best.
    deleted = deleted_laps(race_control, pd.DataFrame(laps))
    if (driver, lap_no) in deleted:
        raise SystemExit(f"lap {lap_no} of car {driver} was deleted by race control; not exporting it")
    laps = [l for l in laps if (l["driver_number"], l["lap_number"]) not in deleted]
    print(f"[export] {len(deleted)} deleted laps excluded from comparisons", flush=True)
    # Conditions from the tyres this lap was run on, not from rain at any point in the session.
    stint = next((st for st in stints if st.get("lap_start") is not None
                  and st["lap_start"] <= lap_no <= (st.get("lap_end") or lap_no)), None)
    compound = (stint or {}).get("compound") or "UNKNOWN"
    start = pd.Timestamp(me["date_start"])
    a = (start - timedelta(seconds=1)).isoformat()
    b = (start + timedelta(seconds=lap_s + 1)).isoformat()
    loc = pd.DataFrame(fetch(client, "location", f"session_key={session_key}&driver_number={driver}"
                                                 f"&date>={a}&date<={b}"))
    loc["lap_t"] = (pd.to_datetime(loc["date"], format="ISO8601") - start).dt.total_seconds()
    loc = loc[(loc.lap_t >= 0) & (loc.lap_t <= lap_s)].sort_values("lap_t").reset_index(drop=True)
    expected = lap_s * 3.7
    print(f"[export] lap {lap_no}: {len(car)} car samples, {len(loc)} position samples "
          f"(about {expected:.0f} expected for each)", flush=True)

    # --- Racing line: official positions fitted into the map box, y flipped for SVG.
    x, y = loc.x.to_numpy(float), loc.y.to_numpy(float)
    # Turn the raw timing coordinates to the circuit's official map orientation (as on broadcasts).
    session_info = sessions[0] if sessions else {}
    corners = corner_markers(loc.x.to_numpy(float), loc.y.to_numpy(float), loc.lap_t.to_numpy(float), lap_s,
                             circuit_info(session_info), corner_names(session_info.get("circuit_key")))
    rotation = circuit_rotation(session_info)
    a = np.deg2rad(rotation)
    x, y = x * np.cos(a) - y * np.sin(a), x * np.sin(a) + y * np.cos(a)
    scale = min((MAP_W - 2 * MAP_PAD) / np.ptp(x), (MAP_H - 2 * MAP_PAD) / np.ptp(y))
    sx = MAP_PAD + (x - x.min()) * scale + ((MAP_W - 2 * MAP_PAD) - np.ptp(x) * scale) / 2
    sy = MAP_H - MAP_PAD - (y - y.min()) * scale - ((MAP_H - 2 * MAP_PAD) - np.ptp(y) * scale) / 2
    loc_speed = np.interp(loc.lap_t, t, speed)
    edges = np.quantile(loc_speed, [0.25, 0.5, 0.75])
    bucket = np.searchsorted(edges, loc_speed)
    segments, i0 = [], 0
    for i in range(1, len(sx) + 1):
        if i == len(sx) or bucket[i] != bucket[i0]:
            j = min(i, len(sx) - 1)  # include the next point so segments join up
            segments.append({"d": path_d(sx[i0:j + 1], sy[i0:j + 1]), "color": SPEED_COLOURS[bucket[i0]]})
            i0 = i
    track_points = [{"pct": round(float(p / lap_s * 100), 2), "x": round(float(u), 1), "y": round(float(v), 1)}
                    for p, u, v in zip(loc.lap_t, sx, sy)]

    # --- Field and teammate comparisons, within the same part of qualifying (Q1/Q2/Q3) as this
    # lap: a pole lap is compared with Q3, not with a quicker Q2 lap (2024 Canada).
    starts = phase_starts(race_control)
    phase = phase_of(me, starts)
    scope = f"Q{phase}" if phase else "SESSION"
    timed_all = flying_laps(laps, starts)
    if not any(l["driver_number"] == driver and l["lap_number"] == lap_no for l in timed_all):
        raise SystemExit(f"lap {lap_no} of car {driver} is not a flying lap; not exporting it")
    timed = [l for l in timed_all if phase is None or phase_of(l, starts) == phase]

    def bests(rows: list[dict]) -> dict:
        out: dict = {}
        for l in rows:
            if l["driver_number"] not in out or l["lap_duration"] < out[l["driver_number"]]["lap_duration"]:
                out[l["driver_number"]] = l
        return out

    best_by_car, best_overall = bests(timed), bests(timed_all)
    fastest = min(l["lap_duration"] for l in timed)
    info = {d["driver_number"]: d for d in drivers}
    team = info[driver]["team_name"]
    mates = [n for n, d in info.items() if d["team_name"] == team and n != driver and n in best_overall]
    if mates:
        mate = mates[0]
        if mate in best_by_car or not phase:
            mate_lap = best_by_car.get(mate) or best_overall[mate]
            gap = mate_lap["lap_duration"] - lap_s
            where = f"IN {scope}" if phase else ""
        else:
            # The teammate was out before this part. Comparing this lap with his lap from an
            # earlier part mixes track conditions (2026 Interlagos, wet to intermediates), so
            # compare both drivers' bests in the last part they both ran.
            shared = [p for l in timed_all if l["driver_number"] in (driver, mate)
                      for p in [phase_of(l, starts)] if p is not None and p < phase]
            pair, common = {}, None
            for p in sorted(set(shared), reverse=True):
                pair = bests([l for l in timed_all if phase_of(l, starts) == p and l["driver_number"] in (driver, mate)])
                if len(pair) == 2:
                    common = p
                    break
            if common is not None:
                gap = pair[mate]["lap_duration"] - pair[driver]["lap_duration"]
                where = f"(BOTH Q{common} BESTS)"
            else:
                gap, where = None, ""
        if gap is None:
            v_mate, v_mate_sub = "–", "NO COMPARABLE TEAMMATE LAP"
        else:
            v_mate = f"{'+' if gap >= 0 else '-'}{abs(gap):.3f}"
            v_mate_sub = f"{'FASTER' if gap >= 0 else 'SLOWER'} THAN {info[mate]['last_name'].upper()} {where}".strip()
    else:
        v_mate, v_mate_sub = "–", "NO TEAMMATE LAP"

    sectors, ranks = [], []
    for i in (1, 2, 3):
        key = f"duration_sector_{i}"
        mine = me[key]
        # Rank against every other driver's best sector in the same part of qualifying.
        others: dict[int, float] = {}
        for l in timed:
            if l.get(key) and l["driver_number"] != driver:
                others[l["driver_number"]] = min(others.get(l["driver_number"], np.inf), l[key])
        field = sorted(others.values())
        rank = 1 + sum(1 for v in field if v < mine - 1e-9)
        ranks.append(rank)
        if rank == 1:
            nxt = field[0] if field else mine
            status, delta = f"FASTEST IN {scope}", f"-{nxt - mine:.3f} vs next best"
        else:
            status, delta = f"P{rank} IN {scope}", f"+{mine - field[0]:.3f} vs {scope} best"
        sectors.append({"label": f"SECTOR {i}", "time": f"{mine:.3f}", "status": status, "delta": delta,
                        "positive": rank == 1})
    best_secs = [str(i + 1) for i, r in enumerate(ranks) if r == 1]
    others = [f"P{r} in sector {i + 1}" for i, r in enumerate(ranks) if r != 1]
    observation = (
        (f"Fastest in sector{'s' if len(best_secs) > 1 else ''} {' and '.join(best_secs)}" if best_secs
         else "Not fastest in any sector") +
        (f"; {', '.join(others)}." if others else ".") +
        f" Lap {f'was the fastest in {scope}' if abs(lap_s - fastest) < 1e-6 else f'{lap_s - fastest:+.3f} off the fastest in {scope}'}."
    )

    # --- Headline numbers from car data.
    dt = np.diff(t, append=lap_s)
    track_len = float(np.sum(speed / 3.6 * dt))
    i_top = int(np.argmax(speed))
    cum = np.cumsum([me["duration_sector_1"], me["duration_sector_2"]])
    top_sector = 1 + int(np.searchsorted(cum, t[i_top]))
    avg_thr = float(np.sum(throttle * dt) / lap_s)
    full_pct = float(np.sum(dt[throttle >= FULL_THROTTLE]) / lap_s * 100)

    # --- Moments: top speed, heaviest braking zone, slowest point.
    zones, k = [], 0
    while k < len(brake):
        if brake[k]:
            j = k
            while j + 1 < len(brake) and brake[j + 1]:
                j += 1
            end = min(len(speed) - 1, j + 3)
            low = k + int(np.argmin(speed[k:end + 1]))
            zones.append((speed[k] - speed[low], k, low))
            k = j + 1
        else:
            k += 1
    drop, kb, kl = max(zones) if zones else (0.0, 0, 0)
    i_min = int(np.argmin(speed))
    moments = [
        {"id": "top-speed", "label": "TOP SPEED", "timestamp": fmt_lap(t[i_top], 1),
         "jumpPct": round(float(t[i_top] / lap_s * 100), 1),
         "description": f"Peak of {speed[i_top]:.0f} km/h in gear {int(gear[i_top])}, in sector {top_sector}.",
         "stat": f"{speed[i_top]:.0f} KM/H · GEAR {int(gear[i_top])}", "accent": "gold"},
        {"id": "heaviest-braking", "label": "HEAVIEST BRAKING", "timestamp": fmt_lap(t[kb], 1),
         "jumpPct": round(float(t[kb] / lap_s * 100), 1),
         "description": f"From {speed[kb]:.0f} down to {speed[kl]:.0f} km/h in {t[kl] - t[kb]:.1f} s, the biggest stop of the lap.",
         "stat": f"-{drop:.0f} KM/H", "accent": "red"},
        {"id": "slowest-point", "label": "SLOWEST POINT", "timestamp": fmt_lap(t[i_min], 1),
         "jumpPct": round(float(t[i_min] / lap_s * 100), 1),
         "description": f"Minimum of {speed[i_min]:.0f} km/h in gear {int(gear[i_min])}.",
         "stat": f"{speed[i_min]:.0f} KM/H · GEAR {int(gear[i_min])}", "accent": "red"},
    ]

    sess = sessions[0] if sessions else {}
    circuit = sess.get("circuit_short_name") or "Circuit"
    year = sess.get("year") or pd.Timestamp(sess.get("date_start", start)).year
    wet = compound in ("INTERMEDIATE", "WET")
    lap_id = lap_id or f"{info[driver]['name_acronym'].lower()}-{slugify(circuit)}-{year}-q"
    m = re.search(r"[?&]v=([A-Za-z0-9_-]{11})", (run.get("source") or {}).get("url") or "")
    video_url = (f"https://www.youtube.com/watch?v={m.group(1)}&t={max(0, int(al['lap_start_video_s']) - 1)}s"
                 if m and has_video else None)
    if has_video:
        placement = (f"ENGINE-SOUND VERIFIED ±{al['uncertainty_s']:.2f} S" if al.get("verified")
                     else f"ESTIMATED ±{al['uncertainty_s']:.2f} S" if al.get("uncertainty_s") else "UNVERIFIED")
    else:
        placement = "OFFICIAL TIMING"
    title = manifest_title((run.get("source") or {}).get("url")) or ""
    meetings = {mt["meeting_key"]: mt for mt in fetch(client, "meetings", f"year={year}")}
    meeting_name = (title.split("|")[1].strip().replace(f"{year} ", "") if "|" in title
                    else (meetings.get(sess.get("meeting_key")) or {}).get("meeting_name") or f"{circuit}")

    analysis = {
        "lapId": lap_id,
        "headline": f"{circuit} · {year} · Qualifying",
        "narrative": f'[NARRATIVE PLACEHOLDER · SEARCH: "{info[driver]["last_name"]} {circuit} {year} '
                     f'{"pole lap" if has_video else "qualifying"}"]',
        "metaLine": f"{team.upper()} · {compound} TYRES · QUALIFYING · LAP {lap_no}",
        "lapTimeFormatted": fmt_lap(lap_s),
        "lapTimeMs": round(lap_s * 1000),
        "lapTimeSub": f"FASTEST IN {scope} · +0.000" if abs(lap_s - fastest) < 1e-6 else f"{lap_s - fastest:+.3f} TO FASTEST IN {scope}",
        "vTeammate": v_mate,
        "vTeammateSub": v_mate_sub,
        "topSpeedKmh": int(round(speed[i_top])),
        "topSpeedSub": f"SECTOR {top_sector} · GEAR {int(gear[i_top])}",
        "avgThrottlePct": int(round(avg_thr)),
        "avgThrottleSub": f"FULL-THROTTLE {full_pct:.0f}% OF LAP",
        "racingLinePath": path_d(sx, sy) + " Z",
        "trackLengthM": int(round(track_len)),
        "sectors": sectors,
        "sectorObservation": observation,
        "telemetry": [
            {"label": "SPEED", "color": "#FFFFFF", "svgPath": trace_path(t, speed, lap_s, 0, max(350, speed.max()))},
            {"label": "THROTTLE", "color": "#5FB87C", "svgPath": trace_path(t, throttle, lap_s, 0, 100)},
            {"label": "BRAKE", "color": "#FF1E56", "svgPath": trace_path(t, brake * 100.0, lap_s, 0, 100, step=True)},
            {"label": "GEAR", "color": "#FFD700", "svgPath": trace_path(t, gear, lap_s, 1, 8, step=True)},
        ],
        "moments": moments,
        # Every car-data reading on the lap for the live telemetry dial:
        # [lap seconds, km/h, throttle %, brake on (0/1), gear, rpm, DRS code (OpenF1 values)].
        "telemetrySamples": dial_samples(tel, lap_s),
        "framesAnalyzed": run.get("frames_analyzed", 0),
        "processingTimeS": run.get("processing_time_s", 0),
        "videoSource": "FORMULA 1 · YOUTUBE",
        # Optional fields for real laps (the page falls back to its mock layout without them).
        "breadcrumb": f"{circuit.upper()} {year} Q",
        "racingLineSegments": segments,
        "trackPoints": track_points,
        "cornerMarkers": corners,
        "cornerLabels": [[0, round(cum[0] / lap_s * 100, 1), "SECTOR 1"],
                         [round(cum[0] / lap_s * 100, 1), round(cum[1] / lap_s * 100, 1), "SECTOR 2"],
                         [round(cum[1] / lap_s * 100, 1), 100, "SECTOR 3"]],
        "source": {
            "kind": "official",
            "kicker": "OFFICIAL TIMING · VIDEO-SYNCED" if has_video else "OFFICIAL TIMING",
            "narrativeNote": "EDITORIAL · NEEDS SOURCE",
            "telemetryNote": "OFFICIAL F1 TIMING DATA VIA OPENF1 · ABOUT 3.7 SAMPLES PER SECOND",
            "footer": "OPENF1 OFFICIAL TIMING · RACING LINE FROM OFFICIAL CAR POSITIONS"
                      + (f" · VIDEO SYNC BY CV PIPELINE ({placement})" if has_video else " · NO VIDEO FOR THIS LAP"),
            "videoUrl": video_url,
            "videoTitle": (title or (run.get("source") or {}).get("title")) if has_video else None,
            "lapStartVideoS": al["lap_start_video_s"] if has_video else 0,
            "placement": placement,
            "hasVideo": has_video,
        },
    }
    fastest_in_session = abs(lap_s - fastest) < 1e-6
    team_hex = "#" + (info[driver].get("team_colour") or "888888")
    summary = {
        "lapId": lap_id,
        "driverSlug": slugify(info[driver]["last_name"]),
        "driverName": f"{info[driver]['first_name']} {info[driver]['last_name']}",
        "driverShortName": info[driver]["last_name"],
        "teamName": team,
        "teamHex": team_hex,
        "year": int(year),
        "circuit": circuit,
        "country": sess.get("country_name") or "",
        "meeting": meeting_name,
        "date": me["date_start"],
        "lapNumber": lap_no,
        "lapS": lap_s,
        "fastestInSession": fastest_in_session,
        "scope": scope,
        "gapToFastest": round(lap_s - fastest, 3),
        "wet": wet,
        "verified": bool(has_video and al.get("verified")),
        "hasVideo": has_video,
        "racingLinePath": analysis["racingLinePath"],
    }
    print(f"[export] {lap_id}: {analysis['lapTimeFormatted']} · teammate {v_mate} · top "
          f"{analysis['topSpeedKmh']} km/h · {len(segments)} line segments", flush=True)
    return analysis, summary


def featured_card(s: dict, first: bool) -> dict:
    badges = [{"label": f"FASTEST IN {s['scope']}" if s["fastestInSession"] else f"+{s['gapToFastest']:.3f} IN {s['scope']}",
               "color": "#FFD700"}]
    if s["hasVideo"]:
        badges.append({"label": "AUDIO-VERIFIED SYNC", "color": "#5FB87C"} if s["verified"]
                      else {"label": "ESTIMATED SYNC", "color": "#888888"})
    else:
        badges.append({"label": "OFFICIAL TIMING", "color": "#888888"})
    venue = VENUE_SLUGS.get(s["circuit"])
    own_outline = venue not in SITE_VENUE_OUTLINES  # the picker route swaps in the venues page's outline
    return {
        "id": s["lapId"], "badges": badges,
        "kicker": f"{s['year']} · {s['circuit'].upper()} · QUALIFYING",
        "headline": s["meeting"],
        "meta": f"{fmt_lap(s['lapS'])} · {s['teamName'].upper()}",
        "glowColor": s["teamHex"], "borderColor": s["teamHex"],
        "svgPath": s["racingLinePath"] if own_outline else "",
        **({"svgViewBox": tight_viewbox(s["racingLinePath"])} if own_outline else {}),
        "svgFit": "meet",
        "venueSlug": venue if not own_outline else None,
        "featured": first, "era": str(s["year"]),
        "conditions": "wet" if s["wet"] else "dry", "sessionType": "qualifying",
    }


def tight_viewbox(path: str, pad: float = 3.0) -> str:
    """SVG viewBox around the points of an M/L path, with a little room for the stroke."""
    nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", path)]
    xs, ys = nums[0::2], nums[1::2]
    x0, y0 = min(xs) - pad, min(ys) - pad
    return f"{x0:.1f} {y0:.1f} {max(xs) - min(xs) + 2 * pad:.1f} {max(ys) - min(ys) + 2 * pad:.1f}"


def lap_record(s: dict) -> dict:
    return {
        "id": s["lapId"], "year": s["year"], "track": f"{s['circuit']} · {s['country']}",
        "team": s["teamName"], "teamColor": s["teamHex"], "session": f"QUALI · LAP {s['lapNumber']}",
        "sessionType": "qualifying", "conditions": "wet" if s["wet"] else "dry", "era": str(s["year"]),
        "timeMs": round(s["lapS"] * 1000), "timeFormatted": fmt_lap(s["lapS"]),
        "result": f"FASTEST IN {s['scope']}" if s["fastestInSession"] else f"+{s['gapToFastest']:.3f} IN {s['scope']}",
        "resultColor": "#FFD700" if s["fastestInSession"] else "#aaaaaa",
    }


def pickers(summaries: list[dict]) -> dict:
    """Lap picker data per driver: up to five featured cards and every lap, newest season first.

    Featured: laps with synced video first (audio-verified before estimated), then laps that
    were fastest in their part of qualifying, then the most recent.
    """
    out: dict = {}
    for slug in sorted({s["driverSlug"] for s in summaries}):
        mine = sorted((s for s in summaries if s["driverSlug"] == slug), key=lambda s: s["date"], reverse=True)
        featured = sorted(mine, key=lambda s: (not s["hasVideo"], not s["verified"], not s["fastestInSession"]))[:5]
        n = len(mine)
        with_video = sum(s["hasVideo"] for s in mine)
        verified = sum(s["verified"] for s in mine)
        short = mine[0]["driverShortName"]
        years = sorted({s["year"] for s in mine}, reverse=True)
        video_note = (f" {with_video} of them are pole laps whose onboard video is synced to that data." if with_video else "")
        out[slug] = {
            "driverName": mine[0]["driverName"], "driverShortName": short,
            "entityHex": mine[0]["teamHex"], "totalLaps": n,
            "eraChips": [str(y) for y in years],
            "intro": (f"{n} {short} qualifying lap{'s' if n != 1 else ''} from official timing: speed, throttle, "
                      f"brake and gear from OpenF1 car data, with the racing line from official car positions."
                      f"{video_note} Pick one to see the full breakdown."),
            "introSub": (f"OFFICIAL TIMING VIA OPENF1 · {with_video} VIDEO-SYNCED"
                         + (f" ({verified} AUDIO-VERIFIED)" if with_video else "")),
            "featuredCaption": ("Pole laps with their onboard video synced, then the best of the rest."
                                if with_video else "Qualifying laps that topped their part of the session, then the latest."),
            "featuredLaps": [featured_card(s, i == 0) for i, s in enumerate(featured)],
            "lapRecords": [lap_record(s) for s in mine],
        }
    return out


# OpenF1 circuit_short_name -> the site's venue slug (frontend/src/data/f1-current-grid.ts). The lap
# picker draws that venue's track outline so a circuit looks the same as on the venues page.
VENUE_SLUGS = {
    "Sakhir": "bahrain", "Jeddah": "jeddah", "Melbourne": "melbourne", "Suzuka": "suzuka", "Shanghai": "shanghai",
    "Miami": "miami", "Imola": "imola", "Monte Carlo": "monaco", "Montreal": "montreal", "Catalunya": "barcelona",
    "Silverstone": "silverstone", "Hungaroring": "hungaroring", "Spa-Francorchamps": "spa", "Zandvoort": "zandvoort",
    "Monza": "monza", "Baku": "baku", "Singapore": "singapore", "Austin": "cota", "Mexico City": "mexico",
    "Interlagos": "interlagos", "Las Vegas": "las-vegas", "Lusail": "qatar", "Yas Marina Circuit": "abu-dhabi",
}

def official_run(client: OpenF1Client, session: dict, lap: dict) -> dict:
    """A run-shaped dict for a lap with no video: OpenF1 car data on lap time, no alignment."""
    sk, driver = session["session_key"], lap["driver_number"]
    start = pd.Timestamp(lap["date_start"])
    a = (start - timedelta(seconds=2)).isoformat()
    b = (start + timedelta(seconds=lap["lap_duration"] + 2)).isoformat()
    car = pd.DataFrame(client.get("car_data", f"session_key={sk}&driver_number={driver}&date>={a}&date<={b}"))
    if car.empty:
        raise ValueError("no car data")
    car["lap_t"] = (pd.to_datetime(car["date"], format="ISO8601") - start).dt.total_seconds()
    car = car.sort_values("lap_t")

    def col(name: str) -> list:
        return [None if pd.isna(v) else float(v) for v in car[name]] if name in car else [None] * len(car)

    return {
        "kind": "official-lap",
        "official": {"session_key": sk, "driver_number": driver, "lap_number": lap["lap_number"],
                     "lap_duration": lap["lap_duration"]},
        "alignment": None,
        "source": {},
        "telemetry": {"lap_t": col("lap_t"), "speed_kmh": col("speed"), "gear": col("n_gear"),
                      "throttle": col("throttle"), "brake": col("brake"), "rpm": col("rpm"), "drs": col("drs")},
    }


def season_best_laps(client: OpenF1Client, year: int) -> list[tuple[dict, dict]]:
    """(session, lap) for every site driver's best non-deleted lap in each completed qualifying session."""
    now = pd.Timestamp.now(tz="UTC")
    out = []
    for session in fetch(client, "sessions", f"year={year}&session_name=Qualifying"):
        if session.get("is_cancelled") or not session.get("date_end") or pd.Timestamp(session["date_end"]) > now:
            continue
        sk = session["session_key"]
        laps = fetch(client, "laps", f"session_key={sk}")
        race_control = fetch(client, "race_control", f"session_key={sk}")
        deleted = deleted_laps(race_control, pd.DataFrame(laps))
        laps = [l for l in laps if (l["driver_number"], l["lap_number"]) not in deleted]
        drivers = {d["driver_number"]: d for d in fetch(client, "drivers", f"session_key={sk}")}
        best: dict[int, dict] = {}
        for lap in flying_laps(laps, phase_starts(race_control)):
            if not lap.get("date_start"):
                continue
            if lap["driver_number"] not in best or lap["lap_duration"] < best[lap["driver_number"]]["lap_duration"]:
                best[lap["driver_number"]] = lap
        for number, lap in sorted(best.items()):
            slug = slugify((drivers.get(number) or {}).get("last_name") or "")
            if slug not in SITE_SLUGS:
                print(f"[export] {session['circuit_short_name']} {year}: car {number} ({slug or '?'}) has no page "
                      f"on the site; skipped", flush=True)
                continue
            out.append((session, lap))
    return out


def write_site_data(out_dir: Path, analyses: dict, summaries: list[dict]) -> None:
    """analyses/<slug>.json per driver, pickers.json, and the generated index.ts that loads them."""
    per_driver = out_dir / "analyses"
    per_driver.mkdir(parents=True, exist_ok=True)
    for old in per_driver.glob("*.json"):
        if old.stem not in analyses:
            old.unlink()
    for slug, laps in analyses.items():
        (per_driver / f"{slug}.json").write_text(json.dumps(laps, separators=(",", ":"), ensure_ascii=False) + "\n")
    (out_dir / "pickers.json").write_text(json.dumps(pickers(summaries), indent=1, ensure_ascii=False) + "\n")
    loaders = "\n".join(f"  {json.dumps(slug)}: () => import('./analyses/{slug}.json').then(m => m.default),"
                         for slug in sorted(analyses))
    (out_dir / "index.ts").write_text(
        "// Generated by backend/pipeline/cv/export_lap.py --all. Do not edit by hand.\n"
        "// One loader per driver, so a lap page only loads that driver's laps.\n"
        "export const LAP_ANALYSIS_LOADERS: Record<string, () => Promise<unknown>> = {\n"
        f"{loaders}\n}}\n")
    legacy = out_dir / "analyses.json"
    if legacy.exists():
        legacy.unlink()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run", nargs="?", help="one run JSON (with --out); or use --all")
    ap.add_argument("--all", action="store_true", help="export every synced run (and --seasons laps) for the site")
    ap.add_argument("--seasons", default="", help="with --all: comma-separated years of data-only best laps, e.g. 2026")
    ap.add_argument("--out", help="output JSON for a single run")
    ap.add_argument("--out-dir", default=str(SITE_DIR), help="with --all: where the site data goes")
    args = ap.parse_args(argv)
    client = OpenF1Client()

    if not args.all:
        if not args.run or not args.out:
            ap.error("give a run and --out, or --all")
        analysis, _ = build(json.loads(Path(args.run).read_text()), client)
        Path(args.out).write_text(json.dumps(analysis, indent=1, ensure_ascii=False) + "\n")
        return 0

    analyses: dict = {}
    summaries: list[dict] = []
    taken: set[tuple] = set()

    def add(analysis: dict, summary: dict) -> None:
        if summary["driverSlug"] not in SITE_SLUGS:
            print(f"[export] {summary['lapId']}: driver {summary['driverSlug']!r} has no page on the site; skipped",
                  flush=True)
            return
        analyses.setdefault(summary["driverSlug"], {})[summary["lapId"]] = analysis
        summaries.append(summary)

    runs = sorted((HERE / "data" / "runs").glob("*-pole.json"))
    for path in runs:
        run = json.loads(path.read_text())
        if run.get("kind") != "pole-lap-sync" or not run["checks"]["all_passed"]:
            print(f"[export] skipping {path.name}: not a pole-lap run with every check passed", flush=True)
            continue
        analysis, summary = build(run, client)
        off = run["official"]
        taken.add((off["session_key"], off["driver_number"], off["lap_number"]))
        add(analysis, summary)

    failed = []
    for year in [int(y) for y in args.seasons.split(",") if y.strip()]:
        todo = season_best_laps(client, year)
        print(f"[export] {year}: {len(todo)} best qualifying laps to export", flush=True)
        for i, (session, lap) in enumerate(todo, 1):
            if (session["session_key"], lap["driver_number"], lap["lap_number"]) in taken:
                continue  # already exported with its synced video
            try:
                analysis, summary = build(official_run(client, session, lap), client)
            except (Exception, SystemExit) as exc:  # noqa: BLE001  one bad lap must not stop the season
                failed.append(f"{session['circuit_short_name']} car {lap['driver_number']} lap {lap['lap_number']}: {exc}")
                print(f"[export] FAILED {failed[-1]}", flush=True)
                continue
            lap_id = summary["lapId"]
            if any(lap_id in laps for laps in analyses.values()):
                lap_id = f"{lap_id}-l{lap['lap_number']}"
                analysis["lapId"] = summary["lapId"] = lap_id
            add(analysis, summary)
            if i % 25 == 0:
                print(f"[export] {year}: {i}/{len(todo)} done", flush=True)

    out_dir = Path(args.out_dir)
    write_site_data(out_dir, analyses, summaries)
    size = sum(f.stat().st_size for f in (out_dir / "analyses").glob("*.json")) / 1e6
    by_driver = ", ".join(f"{k} {len(v)}" for k, v in sorted(analyses.items()))
    print(f"[export] {len(summaries)} laps for {len(analyses)} drivers ({by_driver}); "
          f"{size:.1f} MB of lap data -> {out_dir}" + (f"; {len(failed)} failed" if failed else ""), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
