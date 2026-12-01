"""Check an overlay profile against real footage.

    python calibrate.py --source <file-or-url> --profile f1-onboard-2024 --at 30 [--at 45 ...]

For each requested second, writes to data/debug/<profile>/:
  - frame_<t>.png        the full frame with every ROI box drawn and labelled with what it read
  - frame_<t>_<roi>.png  each ROI crop (digits also thresholded, bars also as the colour mask)
and once per run:
  - glyphs.json / glyphs.png  every character shape seen, with the digit it was read as

Open the PNGs, adjust the boxes and HSV ranges in the profile JSON until every
label is right on several different frames, then set "calibrated": true.
Check glyphs.png; fix any wrong label in glyphs.json, copy it next to the
profile and set "glyphs": "<file>" so extraction uses only reviewed shapes.
Pass many --at values (or use --every) so all ten digits appear.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

import profiles
import source as video_source
from overlay import DigitReader, OverlayReader, bar_mask

HERE = Path(__file__).resolve().parent
COLOURS = {"speed": (255, 255, 0), "gear": (255, 0, 255), "throttle": (0, 255, 0), "brake": (0, 0, 255),
           "laptime": (0, 200, 255)}


def grab(path: str, fps: float, at_s: float):
    cap = cv2.VideoCapture(path)
    cap.set(cv2.CAP_PROP_POS_FRAMES, round(at_s * fps))
    ok, frame = cap.read()
    cap.release()
    if not ok:
        raise RuntimeError(f"no frame at {at_s}s")
    return frame


def annotate(frame, profile: profiles.Profile, values: dict):
    out = frame.copy()
    h, w = frame.shape[:2]
    for name, roi in profile.rois.items():
        x0, y0, x1, y1 = roi.pixels(w, h)
        colour = COLOURS.get(name, (255, 255, 255))
        cv2.rectangle(out, (x0, y0), (x1 - 1, y1 - 1), colour, 2)
        label = f"{name}={values.get(name)}"
        ty = y0 - 6 if y0 > 20 else y1 + 18
        cv2.putText(out, label, (x0, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.putText(out, label, (x0, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.6, colour, 1, cv2.LINE_AA)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", required=True)
    ap.add_argument("--profile", required=True)
    ap.add_argument("--at", type=float, action="append", default=[], help="video second to inspect (repeatable)")
    ap.add_argument("--every", type=float, default=None, help="also inspect a frame every N seconds")
    ap.add_argument("--out-dir", default=None)
    args = ap.parse_args(argv)

    profile = profiles.load(args.profile)
    src = video_source.resolve(args.source)
    if args.every:
        args.at += [round(float(t), 2) for t in np.arange(0, src.duration_s, args.every)]
    if not args.at:
        ap.error("give at least one --at or --every")
    out_dir = Path(args.out_dir) if args.out_dir else HERE / "data" / "debug" / profile.name
    out_dir.mkdir(parents=True, exist_ok=True)
    reader = OverlayReader(profile)
    print(f"[calibrate] {src.title} · {src.width}x{src.height} @ {src.fps} fps", flush=True)

    for at in args.at:
        frame = grab(src.path, src.fps, at)
        values = reader.read(frame)
        stem = f"frame_{at:07.2f}"
        cv2.imwrite(str(out_dir / f"{stem}.png"), annotate(frame, profile, values))
        for name, roi in profile.rois.items():
            crop = roi.crop(frame)
            cv2.imwrite(str(out_dir / f"{stem}_{name}.png"), crop)
            if roi.kind in ("digits", "laptime"):
                cv2.imwrite(str(out_dir / f"{stem}_{name}_binary.png"), DigitReader.binarize(crop))
            else:
                cv2.imwrite(str(out_dir / f"{stem}_{name}_mask.png"), bar_mask(crop, roi))
        print(f"  t={at:.2f}s  " + "  ".join(f"{k}={v}" for k, v in values.items()), flush=True)

    glyphs = reader.digits.glyphs
    if glyphs.images:
        glyphs.save(out_dir / "glyphs.json")
        cv2.imwrite(str(out_dir / "glyphs.png"), glyphs.contact_sheet())
        print(f"[calibrate] {len(glyphs.images)} glyph shapes, labels {sorted({l for l in glyphs.labels if l})}; "
              f"check glyphs.png, fix any wrong label in glyphs.json, then copy it to profiles/ and set "
              f"\"glyphs\" in the profile", flush=True)
    print(f"[calibrate] wrote {out_dir}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
