"""Resolve a --source argument (local file or URL) to a readable video file.

URLs are downloaded once with yt-dlp into data/videos/<sha1-of-url>.<ext> and
reused on later runs. See SPEC.md, "Input footage".
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import cv2

HERE = Path(__file__).resolve().parent
VIDEO_DIR = HERE / "data" / "videos"
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
AUDIO_DIR = HERE / "data" / "audio"
AUDIO_EXTS = {".m4a", ".webm", ".opus", ".mp3", ".aac"}


@dataclass
class VideoSource:
    kind: str  # "file" or "url"
    path: str
    url: str | None
    title: str | None
    fps: float
    width: int
    height: int
    frame_count: int
    duration_s: float

    def to_dict(self) -> dict:
        return asdict(self)


def is_url(value: str) -> bool:
    return value.startswith(("http://", "https://"))


def _ytdlp_cmd() -> list[str]:
    # Prefer the venv's yt-dlp (pinned by requirements.txt) over whatever is on PATH:
    # YouTube breaks old versions often, and a stale system copy fails with HTTP 403.
    if importlib.util.find_spec("yt_dlp") is not None:
        return [sys.executable, "-m", "yt_dlp"]
    exe = shutil.which("yt-dlp")
    if exe:
        return [exe]
    raise RuntimeError("yt-dlp is not installed: pip install -r requirements.txt")


def download(url: str) -> tuple[Path, str | None]:
    """Download `url` with yt-dlp unless it is already cached. Returns (path, title)."""
    VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(url.encode()).hexdigest()[:16]
    meta_path = VIDEO_DIR / f"{key}.json"

    cached = [p for p in VIDEO_DIR.glob(f"{key}.*") if p.suffix in VIDEO_EXTS]
    if cached:
        title = json.loads(meta_path.read_text()).get("title") if meta_path.exists() else None
        print(f"[source] using cached download {cached[0].name}", flush=True)
        return cached[0], title

    print(f"[source] downloading {url}", flush=True)
    cmd = _ytdlp_cmd() + [
        # Best single file up to 1080p in a container OpenCV can read; no audio needed.
        "-f", "bv*[height<=1080][ext=mp4]/bv*[height<=1080]/b[height<=1080]/b",
        "--no-playlist",
        "--print-json",
        "-o", str(VIDEO_DIR / f"{key}.%(ext)s"),
        url,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"yt-dlp failed ({proc.returncode}): {proc.stderr.strip()[-500:]}")

    info = json.loads(proc.stdout.strip().splitlines()[-1])
    meta = {"url": url, "title": info.get("title"), "id": info.get("id"), "extractor": info.get("extractor")}
    meta_path.write_text(json.dumps(meta, indent=2))

    files = [p for p in VIDEO_DIR.glob(f"{key}.*") if p.suffix in VIDEO_EXTS]
    if not files:
        raise RuntimeError(f"yt-dlp reported success but no video file was written for {url}")
    return files[0], meta["title"]


def cached_video_files(url: str) -> list[Path]:
    """Downloaded video files for `url` in the cache (empty if none)."""
    key = hashlib.sha1(url.encode()).hexdigest()[:16]
    return [p for p in VIDEO_DIR.glob(f"{key}.*") if p.suffix in VIDEO_EXTS]


def download_audio(url: str) -> Path:
    """Download only the audio track of `url` (cached), for engine-sound alignment.

    The video download is video-only, so the audio is a separate small file.
    Both streams come from the same upload and share its timeline.
    """
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(url.encode()).hexdigest()[:16]
    cached = [p for p in AUDIO_DIR.glob(f"{key}.*") if p.suffix in AUDIO_EXTS]
    if cached:
        print(f"[source] using cached audio {cached[0].name}", flush=True)
        return cached[0]
    print(f"[source] downloading audio track of {url}", flush=True)
    cmd = _ytdlp_cmd() + ["-f", "ba[ext=m4a]/ba", "--no-playlist", "-o", str(AUDIO_DIR / f"{key}.%(ext)s"), url]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"yt-dlp failed ({proc.returncode}): {proc.stderr.strip()[-500:]}")
    files = [p for p in AUDIO_DIR.glob(f"{key}.*") if p.suffix in AUDIO_EXTS]
    if not files:
        raise RuntimeError(f"yt-dlp reported success but no audio file was written for {url}")
    return files[0]


def probe(path: Path) -> tuple[float, int, int, int]:
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV could not open {path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    cap.release()
    if fps <= 0:
        raise RuntimeError(f"{path} reports no frame rate")
    return fps, width, height, count


def resolve(source: str) -> VideoSource:
    if is_url(source):
        path, title = download(source)
        kind, url = "url", source
    else:
        path = Path(source).expanduser().resolve()
        if not path.exists():
            raise FileNotFoundError(path)
        kind, url, title = "file", None, path.stem
    fps, width, height, count = probe(path)
    return VideoSource(
        kind=kind,
        path=str(path),
        url=url,
        title=title,
        fps=round(fps, 4),
        width=width,
        height=height,
        frame_count=count,
        duration_s=round(count / fps, 3),
    )
