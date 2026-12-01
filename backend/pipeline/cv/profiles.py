"""Overlay profiles: where each broadcast graphic sits and how to read it. See SPEC.md."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

PROFILE_DIR = Path(__file__).resolve().parent / "profiles"
SIGNALS = ("speed", "gear", "throttle", "brake")
ROI_NAMES = SIGNALS + ("laptime",)  # laptime: the running lap timer (polelap.py)


@dataclass
class Roi:
    name: str
    kind: str  # "digits", "bar" or "laptime"
    box: tuple[float, float, float, float]  # x, y, w, h as fractions of the frame
    min: float | None = None
    max: float | None = None
    axis: str = "x"
    origin: str = "start"
    hsv_low: tuple[int, int, int] | None = None
    hsv_high: tuple[int, int, int] | None = None

    def pixels(self, width: int, height: int) -> tuple[int, int, int, int]:
        x, y, w, h = self.box
        x0 = max(0, min(width - 1, round(x * width)))
        y0 = max(0, min(height - 1, round(y * height)))
        x1 = max(x0 + 1, min(width, round((x + w) * width)))
        y1 = max(y0 + 1, min(height, round((y + h) * height)))
        return x0, y0, x1, y1

    def crop(self, frame):
        h, w = frame.shape[:2]
        x0, y0, x1, y1 = self.pixels(w, h)
        return frame[y0:y1, x0:x1]


@dataclass
class Profile:
    name: str
    calibrated: bool
    description: str
    rois: dict[str, Roi] = field(default_factory=dict)
    # Reviewed glyph library for this feed's font (see calibrate.py). When set,
    # digits are read by template matching only, without Tesseract.
    glyphs_path: Path | None = None
    # Lap-timer profiles: how far official car data sits after the on-screen clock, measured
    # with engine sound on that season's videos ({"mean_s", "sd_s", "n", ...}). polelap.py uses it
    # to place laps that have no verified audio.
    clock_offset: dict | None = None


def _validate_roi(name: str, raw: dict) -> Roi:
    kind = raw.get("kind")
    if kind not in ("digits", "bar", "laptime"):
        raise ValueError(f"roi {name}: kind must be 'digits', 'bar' or 'laptime', got {kind!r}")
    box = tuple(float(v) for v in raw["box"])
    if len(box) != 4 or not all(0 <= v <= 1 for v in box) or box[2] <= 0 or box[3] <= 0:
        raise ValueError(f"roi {name}: box must be four fractions [x, y, w, h] with w, h > 0")
    if box[0] + box[2] > 1.0001 or box[1] + box[3] > 1.0001:
        raise ValueError(f"roi {name}: box extends past the frame")
    roi = Roi(name=name, kind=kind, box=box, min=raw.get("min"), max=raw.get("max"))
    if kind == "bar":
        roi.axis = raw.get("axis", "x")
        roi.origin = raw.get("origin", "start")
        if roi.axis not in ("x", "y") or roi.origin not in ("start", "end"):
            raise ValueError(f"roi {name}: axis must be x|y and origin start|end")
        if "hsv_low" not in raw or "hsv_high" not in raw:
            raise ValueError(f"roi {name}: bar rois need hsv_low and hsv_high")
        roi.hsv_low = tuple(int(v) for v in raw["hsv_low"])
        roi.hsv_high = tuple(int(v) for v in raw["hsv_high"])
    return roi


def parse(data: dict, base_dir: Path = PROFILE_DIR) -> Profile:
    rois = {name: _validate_roi(name, raw) for name, raw in data.get("rois", {}).items()}
    unknown = set(rois) - set(ROI_NAMES)
    if unknown:
        raise ValueError(f"profile {data.get('name')}: unknown rois {sorted(unknown)}")
    glyphs_path = None
    if data.get("glyphs"):
        glyphs_path = (base_dir / data["glyphs"]).resolve()
        if not glyphs_path.exists():
            raise ValueError(f"profile {data.get('name')}: glyph library {glyphs_path} not found")
    return Profile(
        name=data["name"],
        calibrated=bool(data.get("calibrated", False)),
        description=data.get("description", ""),
        rois=rois,
        glyphs_path=glyphs_path,
        clock_offset=_clock_offset(data),
    )


def _clock_offset(data: dict) -> dict | None:
    raw = data.get("clock_offset")
    if raw is None:
        return None
    if not isinstance(raw, dict) or not {"mean_s", "sd_s", "n"} <= set(raw):
        raise ValueError(f"profile {data.get('name')}: clock_offset needs mean_s, sd_s and n")
    return raw


def load(name_or_path: str) -> Profile:
    path = Path(name_or_path)
    if not path.suffix:
        path = PROFILE_DIR / f"{name_or_path}.json"
    return parse(json.loads(path.read_text()), base_dir=path.resolve().parent)
