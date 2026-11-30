"""Readers for the broadcast overlay: digits (speed, gear) and fill bars (throttle, brake).

See SPEC.md, "Readers".
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import cv2
import numpy as np
import pytesseract

from profiles import Profile, Roi

TESS_PSMS = (10, 8, 13)  # single character first, then fallbacks
UPSCALE = 3
GLYPH_SIZE = (16, 24)    # width, height of the normalised glyph used for matching
GLYPH_MATCH = 0.90       # minimum correlation to reuse a known glyph
GLYPH_ASPECT_TOL = 0.25  # maximum |log(aspect ratio / known aspect ratio)| for a match
GLYPH_MIN_HEIGHT = 0.6   # components shorter than this share of the tallest one are noise
GLYPH_MIN_BOX_HEIGHT = 0.35  # ... or than this share of the crop height (specks, dotted backgrounds)
GLYPH_MAX_ASPECT = 1.1   # a component wider than this x its height is several touching characters
TIMER_RING_MAX_STD = 2.5  # the timer sits on a flat box: a noisier crop border means the box is not on screen
BAR_COLUMN_FILL = 0.5    # a column/row counts as filled when this share of its pixels is in range


def _normalise(glyph: np.ndarray) -> np.ndarray:
    """Dark-on-white glyph -> zero-mean, unit-norm ink vector at GLYPH_SIZE."""
    ink = 255.0 - cv2.resize(glyph, GLYPH_SIZE, interpolation=cv2.INTER_AREA).astype(np.float32)
    ink -= ink.mean()
    norm = float(np.linalg.norm(ink))
    return (ink / norm).ravel() if norm > 0 else ink.ravel()


def segment_glyphs(binary: np.ndarray) -> list[np.ndarray]:
    """Split a dark-on-white digit crop into per-character crops, left to right.

    Components touching the crop edge are dropped (box borders, digits cut off
    by a box that is too tight), so profile boxes need a few pixels of margin.
    """
    fg = cv2.bitwise_not(binary)
    n, _, stats, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
    h_img, w_img = binary.shape
    boxes = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if x == 0 or y == 0 or x + w >= w_img or y + h >= h_img or area < 4:
            continue
        boxes.append([x, y, x + w, y + h])
    boxes = [b for b in boxes if (b[3] - b[1]) >= GLYPH_MIN_BOX_HEIGHT * h_img]
    if not boxes:
        return []
    tallest = max(b[3] - b[1] for b in boxes)
    boxes = [b for b in boxes if (b[3] - b[1]) >= GLYPH_MIN_HEIGHT * tallest]
    boxes.sort(key=lambda b: b[0])
    # Merge pieces of one character that overlap horizontally (thin fonts break up).
    merged: list[list[int]] = []
    for b in boxes:
        if merged:
            m = merged[-1]
            overlap = min(m[2], b[2]) - max(m[0], b[0])
            if overlap > 0.5 * min(m[2] - m[0], b[2] - b[0]):
                merged[-1] = [min(m[0], b[0]), min(m[1], b[1]), max(m[2], b[2]), max(m[3], b[3])]
                continue
        merged.append(b)
    return [binary[y0:y1, x0:x1] for x0, y0, x1, y1 in _split_touching(binary, merged)]


def _split_touching(binary: np.ndarray, boxes: list[list[int]]) -> list[list[int]]:
    """Split components that are several characters touching (tight italic fonts: "44").

    The expected character width is the median width of the components that
    are not too wide, or 0.75 x height when there are none. Each cut goes at
    the column with the least ink near the expected boundary.
    """
    single = [b[2] - b[0] for b in boxes if (b[2] - b[0]) <= GLYPH_MAX_ASPECT * (b[3] - b[1])]
    out: list[list[int]] = []
    for x0, y0, x1, y1 in boxes:
        w, h = x1 - x0, y1 - y0
        if w <= GLYPH_MAX_ASPECT * h:
            out.append([x0, y0, x1, y1])
            continue
        char_w = float(np.median(single)) if single else 0.75 * h
        parts = max(2, round(w / char_w))
        ink = (binary[y0:y1, x0:x1] < 128).sum(axis=0)
        cuts, step = [0], w / parts
        for k in range(1, parts):
            lo, hi = round(k * step - 0.25 * step), round(k * step + 0.25 * step)
            cuts.append(lo + int(np.argmin(ink[lo:hi])))
        cuts.append(w)
        for a, b in zip(cuts, cuts[1:]):
            cols = np.nonzero(ink[a:b])[0]
            if len(cols):
                rows = np.nonzero((binary[y0:y1, x0 + a:x0 + b] < 128).any(axis=1))[0]
                out.append([x0 + a + cols[0], y0 + rows[0], x0 + a + cols[-1] + 1, y0 + rows[-1] + 1])
    return out


class GlyphLibrary:
    """Known character shapes for one broadcast font.

    A glyph that matches a known shape takes its label; an unseen shape is
    read once with Tesseract and added. Each overlay font therefore costs a
    few dozen OCR calls in total, and reading is template matching after that.
    """

    MAX_RETRIES_FOR_UNLABELLED = 5

    def __init__(self, frozen: bool = False) -> None:
        # frozen: a reviewed library loaded from disk; unseen shapes read as empty
        # instead of being sent to Tesseract, so results are deterministic.
        self.frozen = frozen
        self.vectors: list[np.ndarray] = []
        self.aspects: list[float] = []
        self.labels: list[str | None] = []
        self.images: list[np.ndarray] = []
        self.retries: list[int] = []
        self.ocr_calls = 0

    def classify(self, glyph: np.ndarray) -> int | None:
        """Index of the library entry for this shape (added if new), or None in a frozen library."""
        h, w = glyph.shape
        aspect = w / h
        vec = _normalise(glyph)
        if self.vectors:
            scores = np.stack(self.vectors) @ vec
            ok = np.abs(np.log(np.array(self.aspects) / aspect)) <= GLYPH_ASPECT_TOL
            scores = np.where(ok, scores, -1.0)
            best = int(np.argmax(scores))
            if scores[best] >= GLYPH_MATCH:
                # A shape Tesseract could not read gets a few more tries on new instances.
                if self.labels[best] is None and not self.frozen and self.retries[best] < self.MAX_RETRIES_FOR_UNLABELLED:
                    self.retries[best] += 1
                    self.labels[best] = self._ocr(glyph)
                return best
        if self.frozen:
            return None
        self._add(vec, aspect, self._ocr(glyph), glyph)
        return len(self.labels) - 1

    def read_line(self, binary: np.ndarray) -> str:
        """Tesseract on the whole number, used only to label shapes it could not read alone."""
        big = cv2.resize(binary, None, fx=UPSCALE, fy=UPSCALE, interpolation=cv2.INTER_CUBIC)
        _, big = cv2.threshold(big, 127, 255, cv2.THRESH_BINARY)
        big = cv2.copyMakeBorder(big, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
        self.ocr_calls += 1
        text = pytesseract.image_to_string(big, config="--psm 7 -c tessedit_char_whitelist=0123456789")
        return "".join(ch for ch in text if ch.isdigit())

    def _add(self, vec: np.ndarray, aspect: float, label: str | None, image: np.ndarray) -> None:
        self.vectors.append(vec)
        self.aspects.append(aspect)
        self.labels.append(label)
        self.images.append(image.copy())
        self.retries.append(0)

    def save(self, path: Path) -> None:
        """Write the library as JSON: one entry per shape, bitmap rows as '#'/'.' strings, editable labels."""
        entries = [
            {"label": label, "bitmap": ["".join("#" if px < 128 else "." for px in row) for row in img]}
            for label, img in zip(self.labels, self.images)
        ]
        path.write_text(json.dumps({"glyphs": entries}, indent=1))

    @classmethod
    def load(cls, path: Path, frozen: bool = True) -> "GlyphLibrary":
        lib = cls(frozen=frozen)
        for entry in json.loads(path.read_text())["glyphs"]:
            if entry.get("label") is None:
                continue  # unlabelled shapes in a reviewed library are dropped, not guessed
            img = np.array([[0 if ch == "#" else 255 for ch in row] for row in entry["bitmap"]], np.uint8)
            lib._add(_normalise(img), img.shape[1] / img.shape[0], str(entry["label"]), img)
        return lib

    def _ocr(self, glyph: np.ndarray) -> str | None:
        big = cv2.resize(glyph, None, fx=UPSCALE, fy=UPSCALE, interpolation=cv2.INTER_CUBIC)
        _, big = cv2.threshold(big, 127, 255, cv2.THRESH_BINARY)
        big = cv2.copyMakeBorder(big, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
        for psm in TESS_PSMS:
            self.ocr_calls += 1
            text = pytesseract.image_to_string(big, config=f"--psm {psm} -c tessedit_char_whitelist=0123456789")
            digits = "".join(ch for ch in text if ch.isdigit())
            if len(digits) == 1:
                return digits
        return None

    def contact_sheet(self, cell: int = 48) -> np.ndarray:
        """All known glyphs with their labels, for checking a profile's font by eye."""
        cols = 10
        rows = max(1, -(-len(self.images) // cols))
        sheet = np.full((rows * (cell + 18), cols * cell), 255, np.uint8)
        for i, (img, label) in enumerate(zip(self.images, self.labels)):
            r, c = divmod(i, cols)
            scale = (cell - 8) / max(img.shape)
            g = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
            y, x = r * (cell + 18) + 4, c * cell + 4
            sheet[y:y + g.shape[0], x:x + g.shape[1]] = g
            cv2.putText(sheet, label if label is not None else "?", (x, y + cell + 8),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, 0, 1, cv2.LINE_AA)
        return sheet


class DigitReader:
    """Reads an integer from a digit ROI.

    Whole-crop results are cached on the thresholded crop, since the same
    number stays on screen for many consecutive frames; new crops are split
    into characters and classified through a shared GlyphLibrary.
    """

    def __init__(self, glyphs: GlyphLibrary | None = None, max_glyphs: int = 3) -> None:
        self.cache: dict[bytes, str | None] = {}
        self.glyphs = glyphs or GlyphLibrary()
        self.max_glyphs = max_glyphs  # more characters than this means the box is not on a number

    @property
    def ocr_calls(self) -> int:
        return self.glyphs.ocr_calls

    @staticmethod
    def binarize(crop: np.ndarray) -> np.ndarray:
        """Return a binary image with dark digits on a white background."""
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        # Digits cover a minority of the box. If white is the minority, the
        # digits are light on dark: invert so they come out dark on white.
        if np.count_nonzero(binary) < binary.size / 2:
            binary = cv2.bitwise_not(binary)
        return binary

    def read_digits(self, crop: np.ndarray) -> str | None:
        """The digits in the crop as a string (punctuation dropped), or None."""
        if crop.size == 0:
            return None
        binary = self.binarize(crop)
        key = hashlib.blake2b(binary.tobytes() + str(binary.shape).encode(), digest_size=16).digest()
        if key not in self.cache:
            self.cache[key] = self._read_binary(binary)
        return self.cache[key]

    def read(self, crop: np.ndarray, roi: Roi) -> int | None:
        digits = self.read_digits(crop)
        if digits is None:
            return None
        value = int(digits)
        if roi.min is not None and value < roi.min:
            return None
        if roi.max is not None and value > roi.max:
            return None
        return value

    def _read_binary(self, binary: np.ndarray) -> str | None:
        glyphs = segment_glyphs(binary)
        if not glyphs or len(glyphs) > self.max_glyphs:  # nothing on screen, or noise rather than a number
            return None
        lib = self.glyphs
        known_before = len(lib.labels)
        idx = [lib.classify(g) for g in glyphs]
        if any(i is None for i in idx):
            return None  # frozen library and an unknown shape
        new_or_unread = [i >= known_before or lib.labels[i] is None for i in idx]
        if any(new_or_unread) and not lib.frozen:
            # Second opinion from a whole-number read, used only when it has
            # one digit per shape and agrees with every established shape:
            # - a new shape keeps its single-character label only if the two agree
            # - a shape Tesseract could not read alone takes the whole-number digit
            line = lib.read_line(binary)
            established_agree = all(
                fresh or lib.labels[i] == c for i, fresh, c in zip(idx, new_or_unread, line)
            )
            if len(line) == len(idx) and established_agree:
                for i, fresh, c in zip(idx, new_or_unread, line):
                    if fresh:
                        single = lib.labels[i]
                        lib.labels[i] = c if single in (None, c) else None
        labels = [lib.labels[i] for i in idx]
        if any(label is None for label in labels):
            return None  # one unreadable character makes the whole number unreliable
        return "".join(labels)


def parse_laptime(digits: str) -> tuple[str, float] | None:
    """Lap timer digits -> (kind, seconds).

    The '.' and ':' are too small to be segmented as characters, so the format
    follows from the digit count:
      2 = S.s, 3 = SS.s, 4 = M:SS.s        -> ("running", ...) the clock while the lap runs
      5 = SS.sss, 6 = M:SS.sss             -> ("split", ...) a sector split or the final lap time,
                                              shown for a few seconds at each timing line
    """
    n = len(digits)
    if n in (2, 3, 5):
        whole, frac = (digits[:-1], digits[-1:]) if n < 5 else (digits[:2], digits[2:])
        return ("running" if n < 5 else "split", int(whole) + int(frac) / 10 ** len(frac))
    if n in (4, 6):
        seconds = int(digits[1:3])
        if seconds >= 60:
            return None
        frac = digits[3:]
        return ("running" if n == 4 else "split", int(digits[0]) * 60 + seconds + int(frac) / 10 ** len(frac))
    return None


class LapTimerReader:
    """Reads the lap timer box: the running clock ("15.5", "1:10.5") and the
    splits shown at each timing line ("30.777", "1:28.197")."""

    def __init__(self, glyphs: GlyphLibrary) -> None:
        self.digits = DigitReader(glyphs, max_glyphs=6)

    @staticmethod
    def box_on_screen(crop: np.ndarray, ring: int = 3) -> bool:
        """True when the crop's border is flat, i.e. the timer box is fully on screen.

        Rejects the slide-in/out animation and whatever replaces the box after
        the lap (end cards, the onboard view), which otherwise feed noise shapes
        into the glyph library.
        """
        if crop.size == 0 or min(crop.shape[:2]) <= 2 * ring:
            return False
        g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
        border = np.concatenate([g[:ring].ravel(), g[-ring:].ravel(), g[:, :ring].ravel(), g[:, -ring:].ravel()])
        return float(border.astype(np.float32).std()) <= TIMER_RING_MAX_STD

    def read_full(self, crop: np.ndarray) -> tuple[str, float] | None:
        if not self.box_on_screen(crop):
            return None
        digits = self.digits.read_digits(crop)
        return parse_laptime(digits) if digits else None

    def read(self, crop: np.ndarray, roi: Roi) -> float | None:
        """The running clock only (what calibrate.py and OverlayReader show)."""
        result = self.read_full(crop)
        if result is None or result[0] != "running":
            return None
        value = result[1]
        if roi.min is not None and value < roi.min:
            return None
        if roi.max is not None and value > roi.max:
            return None
        return round(value, 1)


def bar_mask(crop: np.ndarray, roi: Roi) -> np.ndarray:
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    low = np.array(roi.hsv_low, dtype=np.uint8)
    high = np.array(roi.hsv_high, dtype=np.uint8)
    if low[0] <= high[0]:
        return cv2.inRange(hsv, low, high)
    # Hue range wraps around 180 (reds): split into two ranges.
    m1 = cv2.inRange(hsv, low, np.array([179, high[1], high[2]], dtype=np.uint8))
    m2 = cv2.inRange(hsv, np.array([0, low[1], low[2]], dtype=np.uint8), high)
    return cv2.bitwise_or(m1, m2)


def read_bar(crop: np.ndarray, roi: Roi) -> float | None:
    """Fill level 0-100 of a bar that fills from `roi.origin` along `roi.axis`."""
    if crop.size == 0:
        return None
    mask = bar_mask(crop, roi) > 0
    # Share of in-range pixels across the bar's thickness, per position along it.
    profile = mask.mean(axis=0) if roi.axis == "x" else mask.mean(axis=1)
    if roi.origin == "end":
        profile = profile[::-1]
    filled = profile >= BAR_COLUMN_FILL
    length = len(filled)
    if length == 0:
        return None
    # Length of the run starting at the origin, bridging gaps of a couple of
    # pixels (a rounded bar end, anti-aliasing, compression artefacts).
    max_gap = max(2, round(0.02 * length))
    run_end, gap = 0, 0
    for i, f in enumerate(filled):
        if f:
            run_end, gap = i + 1, 0
        else:
            gap += 1
            if gap > max_gap:
                break
    return round(100.0 * run_end / length, 1)


class OverlayReader:
    def __init__(self, profile: Profile) -> None:
        self.profile = profile
        glyphs = GlyphLibrary.load(profile.glyphs_path) if profile.glyphs_path else GlyphLibrary()
        self.digits = DigitReader(glyphs)
        self.timer = LapTimerReader(glyphs)  # shares the library: one font, one set of shapes

    def read(self, frame: np.ndarray) -> dict[str, float | int | None]:
        out: dict[str, float | int | None] = {}
        for name, roi in self.profile.rois.items():
            crop = roi.crop(frame)
            if roi.kind == "digits":
                out[name] = self.digits.read(crop, roi)
            elif roi.kind == "laptime":
                out[name] = self.timer.read(crop, roi)
            else:
                out[name] = read_bar(crop, roi)
        return out
