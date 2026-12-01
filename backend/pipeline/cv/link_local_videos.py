"""Link local copies of the pole-lap videos for personal viewing in `npm run dev`.

    python link_local_videos.py --from-dir ~/Downloads/pole-laps

For every lap with a video in frontend/src/data/generated/laps/analyses/*.json, finds its video in
the folder (by the race in the file name, as batch_polelap.py does) and symlinks it
to frontend/public/local-videos/<lapId>.mp4. That folder is git-ignored, so nothing
is committed or deployed; the lap page only looks for these files in development.
The links point at the original files, so keep the folder where it is.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import batch_polelap

HERE = Path(__file__).resolve().parent
FRONTEND = HERE.parents[2] / "frontend"
ANALYSES = FRONTEND / "src" / "data" / "generated" / "laps" / "analyses"
TARGET = FRONTEND / "public" / "local-videos"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from-dir", required=True, help="folder with the downloaded videos")
    args = ap.parse_args(argv)
    folder = Path(args.from_dir).expanduser()

    TARGET.mkdir(parents=True, exist_ok=True)
    linked, missing = 0, []
    for path in sorted(ANALYSES.glob("*.json")):
        for lap_id, analysis in sorted(json.loads(path.read_text()).items()):
            source = analysis.get("source") or {}
            if not source.get("videoUrl"):
                continue  # official-timing lap with no video
            title = source.get("videoTitle") or ""
            video, _ = batch_polelap.local_files(folder, title)
            if video is None:
                missing.append(f"{lap_id} ({title or 'no title'})")
                continue
            link = TARGET / f"{lap_id}.mp4"
            if link.is_symlink() or link.exists():
                link.unlink()
            link.symlink_to(video.resolve())
            linked += 1
            print(f"  {lap_id:<34} -> {video.name}", flush=True)
    print(f"[link] {linked} linked into {TARGET}" + (f"; no file for: {', '.join(missing)}" if missing else ""), flush=True)
    return 0 if not missing else 1


if __name__ == "__main__":
    sys.exit(main())
