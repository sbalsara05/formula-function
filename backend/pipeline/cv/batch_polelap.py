"""Run polelap.py over a list of pole-lap videos, one at a time.

    python batch_polelap.py manifests/pole-laps-2024.json [--only bahrain,monaco] [--skip-done] [--delete-videos]
    python batch_polelap.py manifests/pole-laps-2024.json --from-dir ~/Downloads/pole-laps [--skip-done]

With --from-dir the videos are read from a folder instead of downloaded: a file
belongs to a manifest entry when its name contains the race ("2024 Japanese
Grand Prix", accents and case ignored). When the file has sound, or a separate
audio file for the same race sits next to it, audio_sync.py runs straight
after and the run is audio-verified if the engine sound gives a clear answer.
Files in that folder are never deleted.

Videos are downloaded and processed strictly one after another, with a pause
between downloads. If a site answers with a sign-in or "not a bot" check the
whole batch stops: the pipeline does not work around those. Each video's run
goes to data/runs/<year>-<race-slug>-pole.json; a summary of every video goes
to data/runs/<manifest-name>-summary.json. With --delete-videos each video is
removed once its run is written, so the batch needs disk for one video at a
time; the run keeps the source URL, so a video can be downloaded again later.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

import audio_sync
import polelap
import source as video_source

HERE = Path(__file__).resolve().parent
RUNS = HERE / "data" / "runs"
PAUSE_BETWEEN_DOWNLOADS_S = 8.0
BLOCKED = ("not a bot", "sign in to confirm", "http error 429")


def slug(text: str) -> str:
    flat = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", flat).strip("-")


def run_id(title: str) -> str:
    race = polelap.race_from_title(title)
    if race is None:
        return slug(title)[:60]
    year, meeting = race
    return f"{year}-{slug(meeting.replace('Grand Prix', ''))}-pole"


def summarise(path: Path) -> dict:
    run = json.loads(path.read_text())
    return {
        "driver_number": run["official"]["driver_number"],
        "lap_number": run["official"]["lap_number"],
        "lap_duration": run["official"]["lap_duration"],
        "lap_start_video_s": run["alignment"]["lap_start_video_s"],
        "split_delay_s": round(run["alignment"]["timer"]["split_lap_start_video_s"]
                               - run["alignment"]["timer"]["clock_lap_start_video_s"], 3)
        if run["alignment"]["timer"]["split_lap_start_video_s"] is not None else None,
        "all_checks_passed": run["checks"]["all_passed"],
        "failed_checks": [k for k, ok in run["checks"]["passed"].items() if not ok],
        "verified": run["alignment"]["verified"],
        # How far the engine sound moved the lap start from the timer's running clock.
        "audio_minus_clock_s": round(run["alignment"]["lap_start_video_s"]
                                     - run["alignment"]["timer"]["clock_lap_start_video_s"], 3)
        if run["alignment"]["verified"] else None,
    }


def has_stream(path: Path, kind: str) -> bool:
    """True if ffprobe finds a stream of `kind` ("v" video, "a" audio) in the file."""
    proc = subprocess.run(["ffprobe", "-v", "error", "-select_streams", kind, "-show_entries", "stream=index",
                           "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return proc.returncode == 0 and bool(proc.stdout.strip())


def local_files(folder: Path, title: str) -> tuple[Path | None, Path | None]:
    """(video file, file with this video's sound) in `folder` for the race named in `title`."""
    race = polelap.race_from_title(title)
    if race is None:
        return None, None
    key = polelap._norm(f"{race[0]} {race[1]}")
    words = set(re.findall(r"[a-z0-9]+", polelap._norm(title)))

    def closeness(p: Path) -> tuple[int, int]:
        # Several videos can name the same race ("360 CAM ... 2024 Monaco Grand Prix"): prefer the
        # file whose name shares the most words with the manifest title, then the shorter name.
        name = set(re.findall(r"[a-z0-9]+", polelap._norm(p.stem)))
        return (-len(words & name), len(p.stem))

    files = sorted((p for p in folder.iterdir() if p.is_file() and key in polelap._norm(p.stem.replace("_", " "))),
                   key=closeness)
    video = next((p for p in files if has_stream(p, "v")), None)
    if video is not None and has_stream(video, "a"):
        return video, video
    audio = next((p for p in files if p != video and has_stream(p, "a")), None)
    return video, audio


def delete_video(url: str) -> float:
    """Remove the cached download for `url` (not its small metadata file). Returns MB freed."""
    freed = 0.0
    for path in video_source.cached_video_files(url):
        freed += path.stat().st_size / 1e6
        path.unlink()
    return round(freed, 1)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("manifest")
    ap.add_argument("--only", help="comma-separated words; run only videos whose title contains one of them")
    ap.add_argument("--skip-done", action="store_true", help="skip videos whose run file already exists")
    ap.add_argument("--delete-videos", action="store_true",
                    help="delete each downloaded video after its run is written (keeps the run and metadata)")
    ap.add_argument("--from-dir", help="read the videos from this folder instead of downloading them")
    args = ap.parse_args(argv)

    manifest = json.loads(Path(args.manifest).read_text())
    videos = manifest["videos"]
    if args.only:
        words = [w.strip().lower() for w in args.only.split(",") if w.strip()]
        videos = [v for v in videos if any(w in v["title"].lower() for w in words)]
    print(f"[batch] {manifest['name']}: {len(videos)} videos", flush=True)

    results = []
    last_download = 0.0
    for i, video in enumerate(videos, 1):
        out = RUNS / f"{run_id(video['title'])}.json"
        row = {"title": video["title"], "url": video["url"], "run": out.name}
        print(f"\n[batch] {i}/{len(videos)} {video['title']}", flush=True)
        if args.skip_done and out.exists():
            row.update(status="skipped (done)", **summarise(out))
            results.append(row)
            continue
        audio = None
        if args.from_dir:
            path, audio = local_files(Path(args.from_dir).expanduser(), video["title"])
            if path is None:
                row.update(status="no file in folder")
                results.append(row)
                continue
            year, meeting = polelap.race_from_title(video["title"])
            cmd = ["--source", str(path), "--source-url", video["url"], "--year", str(year), "--meeting", meeting]
        else:
            wait = PAUSE_BETWEEN_DOWNLOADS_S - (time.monotonic() - last_download)
            if wait > 0:
                time.sleep(wait)
            last_download = time.monotonic()
            cmd = ["--source", video["url"]]
        try:
            code = polelap.main(cmd + ["--profile", manifest["profile"], "--out", str(out)])
            row.update(status="ok" if code == 0 else f"exit {code}")
            if code == 0 and audio is not None:
                try:
                    audio_sync.main([str(out), "--audio", str(audio)])
                except (Exception, SystemExit) as exc:  # noqa: BLE001  the sync run stands without audio
                    row["audio_error"] = str(exc)[-200:]
            if code == 0:
                row.update(summarise(out))
                if args.delete_videos and not args.from_dir:
                    row["video_deleted_mb"] = delete_video(video["url"])
        except SystemExit as exc:          # polelap's own refusals (no timer read, no matching lap, ...)
            row.update(status=f"stopped: {exc}")
        except Exception as exc:           # noqa: BLE001  one bad video must not lose the rest
            message = str(exc)
            row.update(status=f"error: {message[-300:]}")
            if any(b in message.lower() for b in BLOCKED):
                results.append(row)
                print("[batch] the site asked for a sign-in or bot check; stopping the batch", flush=True)
                break
        results.append(row)

    RUNS.mkdir(parents=True, exist_ok=True)
    summary_path = RUNS / f"{manifest['name']}-summary.json"
    summary_path.write_text(json.dumps({"manifest": manifest["name"],
                                        "processed": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                        "videos": results}, indent=1, ensure_ascii=False))
    print("\n[batch] summary", flush=True)
    for r in results:
        detail = (f"car {r['driver_number']:>2} lap {r['lap_number']:>2} {r['lap_duration']:.3f}s "
                  f"split delay {r['split_delay_s']}s checks {'PASS' if r['all_checks_passed'] else 'FAIL ' + ','.join(r['failed_checks'])}"
                  f" audio {'+' + format(r['audio_minus_clock_s'], '.2f') + 's' if r['verified'] else 'not verified'}"
                  if "driver_number" in r else r["status"])
        print(f"  {r['run']:<34} {detail}", flush=True)
    print(f"[batch] wrote {summary_path}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
