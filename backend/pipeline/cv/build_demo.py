"""Bundle pole-lap runs into demo/data.js for the local demo page (demo/index.html).

    python build_demo.py [--videos-dir ~/Downloads/pole-laps]   # reads data/runs/*-pole.json
    python demo_server.py                                        # http://localhost:8765

F1 blocks its YouTube videos from being embedded on other sites, so the page
plays local copies when --videos-dir is given (linked into demo/videos/, which
git ignores); laps without a local file fall back to the YouTube player.

The demo is a local viewer for checking runs by eye; it is not part of the web app.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNS = HERE / "data" / "runs"
OUT = HERE / "demo" / "data.js"
YOUTUBE_ID = re.compile(r"[?&]v=([A-Za-z0-9_-]{11})")


def lap_entry(path: Path, titles: dict[str, str]) -> dict | None:
    run = json.loads(path.read_text())
    if run.get("kind") != "pole-lap-sync":
        return None
    url = run["source"].get("url") or ""
    m = YOUTUBE_ID.search(url)
    if not m:
        return None
    tel, off, al = run["telemetry"], run["official"], run["alignment"]
    duration = off["lap_duration"]
    keep = [i for i, t in enumerate(tel["lap_t"]) if t is not None and -1.0 <= t <= duration + 1.0]
    pick = lambda key: [tel[key][i] for i in keep]  # noqa: E731
    session = off.get("session", {})
    return {
        "id": path.stem,
        "title": titles.get(url) or run["source"].get("title") or path.stem,
        "youtubeId": m.group(1),
        "meeting": session.get("meeting_name") or path.stem,
        "year": session.get("year"),
        "driver": off["driver_number"],
        "lapNumber": off["lap_number"],
        "lapTime": duration,
        "sectors": off["sectors"],
        "lapStart": al["lap_start_video_s"],
        "clockStart": al.get("timer", {}).get("clock_lap_start_video_s"),
        "verified": bool(al.get("verified")),
        "basis": al.get("basis"),
        "uncertainty": al.get("uncertainty_s"),
        "checksPassed": run["checks"]["all_passed"],
        "t": pick("lap_t"), "speed": pick("speed_kmh"), "gear": pick("gear"), "throttle": pick("throttle"),
        "brake": pick("brake"), "rpm": pick("rpm"), "drs": pick("drs"),
    }


def link_local_videos(laps: list[dict], folder: Path, titles: dict[str, str]) -> int:
    """Symlink each lap's local video into demo/videos/<id><ext>; returns how many were found."""
    import batch_polelap  # noqa: PLC0415  (ffprobe-based file matching)
    target = OUT.parent / "videos"
    target.mkdir(exist_ok=True)
    found = 0
    for lap in laps:
        url = f"https://www.youtube.com/watch?v={lap['youtubeId']}"
        video, _ = batch_polelap.local_files(folder, titles.get(url, lap["title"]))
        if video is None:
            continue
        link = target / f"{lap['id']}{video.suffix}"
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to(video.resolve())
        lap["localVideo"] = f"videos/{link.name}"
        found += 1
    return found


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--videos-dir", help="folder with local copies of the videos (played instead of YouTube)")
    args = ap.parse_args()
    titles = {}
    for manifest in (HERE / "manifests").glob("*.json"):
        for v in json.loads(manifest.read_text()).get("videos", []):
            titles[v["url"]] = v["title"]
    laps = [e for p in sorted(RUNS.glob("*-pole.json")) if (e := lap_entry(p, titles))]
    order = {url: i for i, url in enumerate(titles)}  # manifest order = race calendar
    laps.sort(key=lambda e: order.get(f"https://www.youtube.com/watch?v={e['youtubeId']}", 999))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    if args.videos_dir:
        n = link_local_videos(laps, Path(args.videos_dir).expanduser(), titles)
        print(f"[demo] local videos linked for {n} of {len(laps)} laps", flush=True)
    OUT.write_text("window.POLE_LAPS = " + json.dumps(laps, separators=(",", ":"), ensure_ascii=False) + ";\n")
    print(f"[demo] {len(laps)} laps ({sum(e['verified'] for e in laps)} audio-verified), "
          f"{OUT.stat().st_size / 1024:.0f} KB -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
