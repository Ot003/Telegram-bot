"""OnnTyme Media settings, read from environment variables (or the repo's .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class MediaSettings:
    # Script writing: the same free Gemini key the assistant uses.
    gemini_api_key: str = field(default_factory=lambda: _env("GEMINI_API_KEY") or _env("GOOGLE_API_KEY"))
    gemini_model: str = field(default_factory=lambda: _env("MEDIA_GEMINI_MODEL", "gemini-flash-latest"))
    # draft = free title cards; standard = AI pictures with a slow zoom; cinematic = AI video clips per scene.
    quality: str = field(default_factory=lambda: _env("MEDIA_QUALITY", "cinematic" if _env("FAL_KEY") else "draft"))
    fal_key: str = field(default_factory=lambda: _env("FAL_KEY"))
    fal_image_model: str = field(default_factory=lambda: _env("FAL_IMAGE_MODEL", "fal-ai/flux/schnell"))
    # Takes character reference images, so the same faces appear in every scene. Empty = don't use refs.
    fal_edit_model: str = field(default_factory=lambda: _env("FAL_EDIT_MODEL", "fal-ai/nano-banana/edit"))
    # Image-to-video model used at cinematic quality.
    fal_video_model: str = field(default_factory=lambda: _env(
        "FAL_VIDEO_MODEL", "bytedance/seedance-2.0/fast/image-to-video"))
    fal_video_resolution: str = field(default_factory=lambda: _env("FAL_VIDEO_RESOLUTION", "720p"))
    # For the cost estimate shown before rendering. Check fal.ai model pages for current prices.
    price_per_image: float = field(default_factory=lambda: float(_env("FAL_IMAGE_PRICE", "0.04")))
    price_per_video_second: float = field(default_factory=lambda: float(_env("FAL_VIDEO_PRICE_PER_SECOND", "0.25")))
    # Who makes the video: "onntyme" (our pipeline) or "supercool" (SuperCool's agent, your SuperCool credits).
    engine: str = field(default_factory=lambda: _env("MEDIA_ENGINE", "onntyme"))
    supercool_api_key: str = field(default_factory=lambda: _env("SUPERCOOL_API_KEY"))
    # Narration voice; any edge-tts voice (list them with: edge-tts --list-voices).
    narrator_voice: str = field(default_factory=lambda: _env("MEDIA_VOICE") or _env("TTS_VOICE", "en-US-GuyNeural"))
    aspect: str = field(default_factory=lambda: _env("MEDIA_ASPECT", "9:16"))
    scenes: int = field(default_factory=lambda: int(_env("MEDIA_SCENES", "5")))
    output_dir: str = field(default_factory=lambda: _env("MEDIA_OUTPUT_DIR", "media_output"))
    # Optional background music file mixed quietly under the narration.
    music_path: str = field(default_factory=lambda: _env("MEDIA_MUSIC"))


QUALITIES = ("draft", "standard", "cinematic")
ENGINES = ("onntyme", "supercool")

ASPECTS = {"9:16": (720, 1280), "16:9": (1280, 720), "1:1": (1080, 1080), "4:5": (864, 1080)}


def frame_size(aspect: str) -> tuple[int, int]:
    if aspect not in ASPECTS:
        raise ValueError(f"Unknown aspect {aspect!r}; use one of {', '.join(ASPECTS)}")
    return ASPECTS[aspect]
