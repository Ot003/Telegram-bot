"""Shared paths, config loading and small ffmpeg helpers."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPTS = ROOT / "scripts"
EPISODES = ROOT / "episodes"
ASSETS = ROOT / "assets"

# Free Microsoft neural voices, handed out to new characters in this order.
MALE_VOICES = [
    "en-US-AndrewNeural", "en-US-BrianNeural", "en-US-ChristopherNeural", "en-US-EricNeural",
    "en-US-RogerNeural", "en-US-SteffanNeural", "en-GB-RyanNeural", "en-AU-WilliamNeural",
]
FEMALE_VOICES = [
    "en-US-AvaNeural", "en-US-EmmaNeural", "en-US-JennyNeural", "en-US-AriaNeural",
    "en-US-MichelleNeural", "en-GB-SoniaNeural", "en-GB-LibbyNeural", "en-AU-NatashaNeural",
]


def load_json(path: Path, default=None):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def show_config() -> dict:
    return load_json(ROOT / "show.json", {})


def cast_config() -> dict:
    return load_json(ROOT / "cast.json", {})


def slug(text: str, limit: int = 48) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:limit].strip("-") or "scene"


def location_of(heading: str) -> str:
    """'INT. NIC'S KITCHEN - MORNING' -> "NIC'S KITCHEN" (time of day dropped)."""
    h = re.sub(r"^\s*(?:\d+\.?\s*)?(INT\./EXT\.?|INT\.?|EXT\.?|I/E\.?|SCENE\s*\d*\s*[:.\-]?)\s*", "", heading, flags=re.I)
    h = re.split(r"\s[-–—]\s", h)[0]
    return h.strip(" :.-") or heading


def run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"command failed: {' '.join(cmd[:6])} ...\n{proc.stderr[-2000:]}")


def ffmpeg(*args: str) -> None:
    run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args])


def duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    ).stdout.strip()
    return float(out or 0)
