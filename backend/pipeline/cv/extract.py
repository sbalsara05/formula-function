"""Extract per-frame telemetry from the broadcast overlay of an onboard video.

    python extract.py --source <file-or-url> --profile f1-onboard-2024 \
        --start 12.0 --end 105.0 --out data/runs/<run-id>.json

See SPEC.md for what each field means.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

import clean as cleaning
import profiles
import source as video_source
from overlay import OverlayReader

CV_PIPELINE_VERSION = "cv-0.2.0"


def _json_list(values: np.ndarray, digits: int = 2) -> list:
    return [None if (v is None or (isinstance(v, float) and math.isnan(v))) else round(float(v), digits) for v in values]


def read_window(path: str, fps: float, start_s: float, end_s: float | None, reader: OverlayReader,
                stride: int = 1, progress_every: int = 250) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV could not open {path}")
    start_frame = max(0, round(start_s * fps))
    cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame)
    end_frame = round(end_s * fps) if end_s is not None else None

    times: list[float] = []
    raw: dict[str, list[float]] = {name: [] for name in reader.profile.rois}
    idx = start_frame
    t0 = time.monotonic()
    while end_frame is None or idx < end_frame:
        ok, frame = cap.read()
        if not ok:
            break
        if (idx - start_frame) % stride == 0:
            values = reader.read(frame)
            times.append((idx - start_frame) / fps)
            for name in raw:
                v = values.get(name)
                raw[name].append(np.nan if v is None else float(v))
            n = len(times)
            if n % progress_every == 0:
                rate = n / max(1e-6, time.monotonic() - t0)
                print(f"  {n} frames read ({rate:.0f}/s, {reader.digits.ocr_calls} OCR calls)", flush=True)
        idx += 1
    cap.release()
    return np.array(times), {k: np.array(v, dtype=float) for k, v in raw.items()}


def build_run(src: video_source.VideoSource, profile: profiles.Profile, start_s: float, end_s: float | None,
              t: np.ndarray, raw: dict[str, np.ndarray], stride: int) -> dict:
    cleaned = cleaning.clean(t, raw)
    n = len(t)
    signals = list(raw)
    valid = np.stack([~np.isnan(raw[s]) for s in signals]) if signals and n else np.zeros((0, 0), bool)
    confidence = float(valid.mean()) if valid.size else 0.0

    coverage = {}
    for s in signals:
        coverage[s] = {
            "raw": round(float(np.mean(~np.isnan(raw[s]))), 4) if n else 0.0,
            "cleaned": round(float(np.mean(~np.isnan(cleaned[s]))), 4) if n else 0.0,
        }

    samples: dict[str, list] = {"t": _json_list(t, 4)}
    names = {"speed": "speed_kmh", "gear": "gear", "throttle": "throttle", "brake": "brake"}
    for s in signals:
        samples[names[s]] = _json_list(cleaned[s], 1 if s != "gear" else 0)
    if "distance" in cleaned:
        samples["distance_m"] = _json_list(cleaned["distance"], 1)
    for s in signals:
        samples[f"raw_{s}"] = _json_list(raw[s], 1)

    return {
        "cv_pipeline_version": CV_PIPELINE_VERSION,
        "processing_date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": src.to_dict(),
        "profile": {"name": profile.name, "calibrated": profile.calibrated,
                    "glyphs": profile.glyphs_path.name if profile.glyphs_path else None},
        "window": {"start_s": start_s, "end_s": end_s if end_s is not None else round(start_s + (t[-1] if n else 0), 3),
                   "stride": stride},
        "frames_analyzed": n,
        "confidence_score": round(confidence, 4),
        "coverage": coverage,
        "samples": samples,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", required=True, help="local video file or URL (downloaded with yt-dlp)")
    ap.add_argument("--profile", required=True, help="profile name in profiles/ or a path to a profile JSON")
    ap.add_argument("--start", type=float, default=0.0, help="video second to start at")
    ap.add_argument("--end", type=float, default=None, help="video second to stop at (default: end of video)")
    ap.add_argument("--stride", type=int, default=1, help="read every Nth frame (default 1 = every frame)")
    ap.add_argument("--out", required=True, help="output JSON path")
    ap.add_argument("--allow-uncalibrated", action="store_true",
                    help="run with a profile that has not been checked against real footage")
    args = ap.parse_args(argv)

    profile = profiles.load(args.profile)
    if not profile.calibrated and not args.allow_uncalibrated:
        print(f"Profile {profile.name} is not calibrated. Run calibrate.py on this footage, confirm the boxes, "
              f"set \"calibrated\": true, or pass --allow-uncalibrated.", file=sys.stderr)
        return 2
    if args.stride < 1:
        ap.error("--stride must be >= 1")
    if not set(profile.rois) <= set(profiles.SIGNALS):
        print(f"Profile {profile.name} reads a lap timer, not telemetry; use polelap.py.", file=sys.stderr)
        return 2

    src = video_source.resolve(args.source)
    print(f"[extract] {src.title} · {src.width}x{src.height} @ {src.fps} fps · {src.duration_s:.1f}s", flush=True)
    if args.end is not None and args.end <= args.start:
        ap.error("--end must be after --start")

    reader = OverlayReader(profile)
    started = time.monotonic()
    t, raw = read_window(src.path, src.fps, args.start, args.end, reader, stride=args.stride)
    if len(t) == 0:
        print("[extract] no frames read in that window", file=sys.stderr)
        return 1
    run =build_run(src, profile, args.start, args.end, t, raw, args.stride)
    run["processing_time_s"] = round(time.monotonic() - started, 2)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(run, indent=1))
    cov = ", ".join(f"{k} {v['raw']:.0%}/{v['cleaned']:.0%}" for k, v in run["coverage"].items())
    print(f"[extract] {run['frames_analyzed']} frames in {run['processing_time_s']}s "
          f"({reader.digits.ocr_calls} OCR calls) · confidence {run['confidence_score']:.2f}", flush=True)
    print(f"[extract] coverage raw/cleaned: {cov}", flush=True)
    print(f"[extract] wrote {out}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
