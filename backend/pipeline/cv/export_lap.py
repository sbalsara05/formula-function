"""Export synced pole-lap runs as data for the driver lap pages and lap pickers.

    python export_lap.py --all          # every data/runs/*-pole.json -> frontend/src/data/generated/laps/
    python export_lap.py data/runs/2024-japanese-pole.json --out /tmp/lap.json   # one lap, for checking

--all writes two files: analyses.json ({driver slug: {lap id: LapAnalysis}}) and
pickers.json ({driver slug: lap picker data}). Lap ids are <driver code>-<circuit>-<year>-q,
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
SITE_SLUGS = set(re.findall(r"slug: '([a-z0-9-]+)'", SERIES_CONFIG.read_text())) if SERIES_CONFIG.exists() else set()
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


def fetch(client: OpenF1Client, endpoint: str, query: str) -> list[dict]:
    rows = client.get(endpoint, query)
    print(f"[export] OpenF1 /{endpoint}: {len(rows)} rows", flush=True)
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


def circuit_rotation(session: dict) -> float:
    """Degrees to rotate a circuit's timing coordinates to its official map orientation.

    From the MultiViewer circuit API (the source FastF1 uses for this, and the one the
    signature pipeline already reads corner labels from). 0 if unavailable.
    """
    key, year = session.get("circuit_key"), session.get("year")
    if key is None or year is None:
        return 0.0
    try:
        resp = requests.get(f"https://api.multiviewer.app/api/v1/circuits/{key}/{year}",
                            headers={"User-Agent": "formula-function-cv-pipeline/0.2"}, timeout=30)
        resp.raise_for_status()
        rotation = float(resp.json().get("rotation") or 0.0)
    except Exception as exc:  # orientation is cosmetic; keep the raw orientation
        print(f"[export] circuit rotation unavailable for circuit {key}: {exc}", flush=True)
        return 0.0
    print(f"[export] circuit {key} rotated {rotation:.0f} degrees to its official orientation", flush=True)
    return rotation


def phase_starts(race_control: list[dict]) -> list[tuple[int, pd.Timestamp]]:
    """(qualifying phase, start time) from race control's SESSION STARTED messages."""
    out = [(int(m["qualifying_phase"]), pd.Timestamp(m["date"])) for m in race_control
           if m.get("qualifying_phase") and (m.get("message") or "").upper() == "SESSION STARTED"]
    return sorted(out, key=lambda x: x[1])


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


def build(run: dict, client: OpenF1Client, lap_id: str | None = None) -> tuple[dict, dict]:
    """(LapAnalysis, picker summary) for one synced run."""
    off, al, tel = run["official"], run["alignment"], run["telemetry"]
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
    stints = fetch(client, "stints", f"session_key={session_key}&driver_number={driver}")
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
    rotation = circuit_rotation(sessions[0] if sessions else {})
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
    phase = phase_of(me, phase_starts(race_control))
    scope = f"Q{phase}" if phase else "SESSION"
    starts = phase_starts(race_control)
    timed_all = [l for l in laps if l.get("lap_duration")]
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
        in_scope = mate in best_by_car
        mate_lap = best_by_car[mate] if in_scope else best_overall[mate]
        gap = mate_lap["lap_duration"] - lap_s
        v_mate = f"{'+' if gap >= 0 else '-'}{abs(gap):.3f}"
        where = f"IN {scope}" if in_scope else f"(HIS BEST, Q{phase_of(mate_lap, starts)})" if phase else ""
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
    m = re.search(r"[?&]v=([A-Za-z0-9_-]{11})", run["source"].get("url") or "")
    video_url = f"https://www.youtube.com/watch?v={m.group(1)}&t={max(0, int(al['lap_start_video_s']) - 1)}s" if m else None
    placement = (f"ENGINE-SOUND VERIFIED ±{al['uncertainty_s']:.2f} S" if al.get("verified")
                 else f"ESTIMATED ±{al['uncertainty_s']:.2f} S" if al.get("uncertainty_s") else "UNVERIFIED")

    analysis = {
        "lapId": lap_id,
        "headline": f"{circuit} · {year} · Qualifying",
        "narrative": f'[NARRATIVE PLACEHOLDER · SEARCH: "{info[driver]["last_name"]} {circuit} {year} pole lap"]',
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
        "framesAnalyzed": run["frames_analyzed"],
        "processingTimeS": run.get("processing_time_s", 0),
        "videoSource": "FORMULA 1 · YOUTUBE",
        # Optional fields for real laps (the page falls back to its mock layout without them).
        "breadcrumb": f"{circuit.upper()} {year} Q",
        "racingLineSegments": segments,
        "trackPoints": track_points,
        "cornerLabels": [[0, round(cum[0] / lap_s * 100, 1), "SECTOR 1"],
                         [round(cum[0] / lap_s * 100, 1), round(cum[1] / lap_s * 100, 1), "SECTOR 2"],
                         [round(cum[1] / lap_s * 100, 1), 100, "SECTOR 3"]],
        "source": {
            "kind": "official",
            "kicker": "OFFICIAL TIMING · VIDEO-SYNCED",
            "narrativeNote": "EDITORIAL · NEEDS SOURCE",
            "telemetryNote": "OFFICIAL F1 TIMING DATA VIA OPENF1 · ABOUT 3.7 SAMPLES PER SECOND",
            "footer": f"OPENF1 OFFICIAL TIMING · RACING LINE FROM OFFICIAL CAR POSITIONS · "
                      f"VIDEO SYNC BY CV PIPELINE ({placement})",
            "videoUrl": video_url,
            "videoTitle": manifest_title(run["source"].get("url")) or run["source"].get("title"),
            "lapStartVideoS": al["lap_start_video_s"],
            "placement": placement,
        },
    }
    fastest_in_session = abs(lap_s - fastest) < 1e-6
    team_hex = "#" + (info[driver].get("team_colour") or "888888")
    summary = {
        "lapId": lap_id,
        "driverSlug": info[driver]["last_name"].lower(),
        "driverName": f"{info[driver]['first_name']} {info[driver]['last_name']}",
        "driverShortName": info[driver]["last_name"],
        "teamName": team,
        "teamHex": team_hex,
        "year": int(year),
        "circuit": circuit,
        "country": sess.get("country_name") or "",
        "meeting": (manifest_title(run["source"].get("url")) or "").split("|")[1].strip()
                   if "|" in (manifest_title(run["source"].get("url")) or "") else f"{year} {circuit}",
        "lapNumber": lap_no,
        "lapS": lap_s,
        "fastestInSession": fastest_in_session,
        "scope": scope,
        "gapToFastest": round(lap_s - fastest, 3),
        "wet": wet,
        "verified": bool(al.get("verified")),
        "racingLinePath": analysis["racingLinePath"],
    }
    print(f"[export] {lap_id}: {analysis['lapTimeFormatted']} · teammate {v_mate} · top "
          f"{analysis['topSpeedKmh']} km/h · {len(segments)} line segments", flush=True)
    return analysis, summary


def featured_card(s: dict, first: bool) -> dict:
    badges = [{"label": f"FASTEST IN {s['scope']}" if s["fastestInSession"] else f"+{s['gapToFastest']:.3f} IN {s['scope']}",
               "color": "#FFD700"}]
    badges.append({"label": "AUDIO-VERIFIED SYNC", "color": "#5FB87C"} if s["verified"]
                  else {"label": "ESTIMATED SYNC", "color": "#888888"})
    return {
        "id": s["lapId"], "badges": badges,
        "kicker": f"{s['year']} · {s['circuit'].upper()} · QUALIFYING",
        "headline": s["meeting"].replace(f"{s['year']} ", ""),
        "meta": f"{fmt_lap(s['lapS'])} · {s['teamName'].upper()}",
        "glowColor": s["teamHex"], "borderColor": s["teamHex"],
        # Whole track outline, framed tightly; the card draws it between the badges and the title.
        "svgPath": s["racingLinePath"], "svgViewBox": tight_viewbox(s["racingLinePath"]), "svgFit": "meet",
        "venueSlug": VENUE_SLUGS.get(s["circuit"]),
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
    """Lap picker data per driver: up to five featured cards (audio-verified first) and every lap."""
    out: dict = {}
    for slug in sorted({s["driverSlug"] for s in summaries}):
        mine = sorted((s for s in summaries if s["driverSlug"] == slug), key=lambda s: s["lapId"])
        mine.sort(key=lambda s: (s["year"], CALENDAR.get(s["circuit"], 99)))
        featured = sorted(mine, key=lambda s: (not s["verified"], CALENDAR.get(s["circuit"], 99)))[:5]
        n, verified = len(mine), sum(s["verified"] for s in mine)
        years = sorted({s["year"] for s in mine})
        out[slug] = {
            "driverName": mine[0]["driverName"], "driverShortName": mine[0]["driverShortName"],
            "entityHex": mine[0]["teamHex"], "totalLaps": n,
            "eraChips": [str(y) for y in years],
            "intro": (f"{n} {mine[0]['driverShortName']} lap{'s' if n != 1 else ''} synced to official timing. "
                      f"Each pole-lap video from the FORMULA 1 YouTube channel is matched to OpenF1 car data: "
                      f"speed, throttle, brake and gear, with the racing line from official car positions. "
                      f"Pick one to see the full breakdown."),
            "introSub": f"CV PIPELINE · {verified} OF {n} AUDIO-VERIFIED · OFFICIAL TIMING VIA OPENF1",
            "featuredCaption": "Qualifying laps with their onboard video synced to official timing.",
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

# Race order for 2024 (OpenF1 circuit_short_name), used to list laps in calendar order.
CALENDAR = {c: i for i, c in enumerate([
    "Sakhir", "Jeddah", "Melbourne", "Suzuka", "Shanghai", "Miami", "Imola", "Monte Carlo", "Montreal",
    "Catalunya", "Spielberg", "Silverstone", "Hungaroring", "Spa-Francorchamps", "Zandvoort", "Monza", "Baku",
    "Singapore", "Austin", "Mexico City", "Interlagos", "Las Vegas", "Lusail", "Yas Marina Circuit"])}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run", nargs="?", help="one run JSON (with --out); or use --all")
    ap.add_argument("--all", action="store_true", help="export every data/runs/*-pole.json for the site")
    ap.add_argument("--out", help="output JSON for a single run")
    ap.add_argument("--out-dir", default=str(SITE_DIR), help="with --all: where analyses.json and pickers.json go")
    args = ap.parse_args(argv)
    client = OpenF1Client()

    if not args.all:
        if not args.run or not args.out:
            ap.error("give a run and --out, or --all")
        analysis, _ = build(json.loads(Path(args.run).read_text()), client)
        Path(args.out).write_text(json.dumps(analysis, indent=1, ensure_ascii=False) + "\n")
        return 0

    runs = sorted((HERE / "data" / "runs").glob("*-pole.json"))
    analyses: dict = {}
    summaries = []
    for path in runs:
        run = json.loads(path.read_text())
        if run.get("kind") != "pole-lap-sync" or not run["checks"]["all_passed"]:
            print(f"[export] skipping {path.name}: not a pole-lap run with every check passed", flush=True)
            continue
        analysis, summary = build(run, client)
        if summary["driverSlug"] not in SITE_SLUGS:
            raise SystemExit(f"{path.name}: driver slug {summary['driverSlug']!r} is not on the site "
                             f"(series-config.ts); add a mapping")
        analyses.setdefault(summary["driverSlug"], {})[summary["lapId"]] = analysis
        summaries.append(summary)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "analyses.json").write_text(json.dumps(analyses, separators=(",", ":"), ensure_ascii=False) + "\n")
    (out_dir / "pickers.json").write_text(json.dumps(pickers(summaries), indent=1, ensure_ascii=False) + "\n")
    sizes = ", ".join(f"{f}: {(out_dir / f).stat().st_size / 1024:.0f} KB" for f in ("analyses.json", "pickers.json"))
    by_driver = ", ".join(f"{k} {len(v)}" for k, v in sorted(analyses.items()))
    print(f"[export] {len(summaries)} of {len(runs)} runs exported ({by_driver}); {sizes} -> {out_dir}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
