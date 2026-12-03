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
    # Pictures and clips: "cards" (free, offline title cards) or "fal" (AI images/video, paid per use).
    provider: str = field(default_factory=lambda: _env("MEDIA_PROVIDER", "fal" if _env("FAL_KEY") else "cards"))
    fal_key: str = field(default_factory=lambda: _env("FAL_KEY"))
    fal_image_model: str = field(default_factory=lambda: _env("FAL_IMAGE_MODEL", "fal-ai/flux/schnell"))
    # Takes character reference images, so the same faces appear in every scene. Empty = don't use refs.
    fal_edit_model: str = field(default_factory=lambda: _env("FAL_EDIT_MODEL", "fal-ai/nano-banana/edit"))
    # Image-to-video model. Empty = keep stills and animate them with a slow zoom (much cheaper).
    fal_video_model: str = field(default_factory=lambda: _env("FAL_VIDEO_MODEL"))
    # Narration voice; any edge-tts voice (list them with: edge-tts --list-voices).
    narrator_voice: str = field(default_factory=lambda: _env("MEDIA_VOICE") or _env("TTS_VOICE", "en-US-GuyNeural"))
    aspect: str = field(default_factory=lambda: _env("MEDIA_ASPECT", "9:16"))
    scenes: int = field(default_factory=lambda: int(_env("MEDIA_SCENES", "5")))
    output_dir: str = field(default_factory=lambda: _env("MEDIA_OUTPUT_DIR", "media_output"))
    # Optional background music file mixed quietly under the narration.
    music_path: str = field(default_factory=lambda: _env("MEDIA_MUSIC"))


ASPECTS = {"9:16": (720, 1280), "16:9": (1280, 720), "1:1": (1080, 1080), "4:5": (864, 1080)}


def frame_size(aspect: str) -> tuple[int, int]:
    if aspect not in ASPECTS:
        raise ValueError(f"Unknown aspect {aspect!r}; use one of {', '.join(ASPECTS)}")
    return ASPECTS[aspect]
