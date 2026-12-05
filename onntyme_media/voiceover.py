"""Voiceover: text-to-speech with edge-tts (free neural voices, no API key).

Used for the assistant's spoken replies and for video narration.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path

log = logging.getLogger(__name__)

MAX_TTS_CHARS = 2500


class VoiceUnavailable(RuntimeError):
    pass


def _strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").replace("&quot;", '"')


async def _save_mp3(text: str, voice: str, path: Path) -> None:
    try:
        import edge_tts  # type: ignore
    except ImportError as e:
        raise VoiceUnavailable("Voiceover needs edge-tts: pip install edge-tts") from e
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or None
    await edge_tts.Communicate(text, voice, proxy=proxy).save(str(path))


class Voice:
    def __init__(self, tts_voice: str):
        self.tts_voice = tts_voice

    @staticmethod
    def speakable(text: str) -> str:
        text = _strip_html(text)
        text = re.sub(r"https?://\S+", "", text)       # don't read URLs aloud
        text = re.sub(r"[*_`#>|]+", "", text)
        text = re.sub(r"\n{2,}", ". ", text)
        return text.strip()[:MAX_TTS_CHARS]

    async def narrate(self, text: str, out_path: Path, voice: str | None = None) -> Path:
        """Write narration for `text` to an MP3 file and return its path."""
        spoken = self.speakable(text)
        if not spoken:
            raise VoiceUnavailable("Nothing to say aloud.")
        await _save_mp3(spoken, voice or self.tts_voice, out_path)
        return out_path

    async def synthesize(self, text: str, voice: str | None = None) -> tuple[bytes, str, str]:
        """Returns (audio_bytes, filename, mime). OGG/Opus when ffmpeg is available, else MP3.
        `voice` overrides the default voice for this reply."""
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = await self.narrate(text, Path(tmp) / "reply.mp3", voice)
            if shutil.which("ffmpeg"):
                ogg = Path(tmp) / "reply.ogg"
                proc = await asyncio.create_subprocess_exec(
                    "ffmpeg", "-y", "-loglevel", "error", "-i", str(mp3),
                    "-c:a", "libopus", "-b:a", "48k", "-ac", "1", str(ogg),
                )
                if await proc.wait() == 0 and ogg.exists():
                    return ogg.read_bytes(), "reply.ogg", "audio/ogg"
                log.warning("ffmpeg conversion failed; sending MP3")
            return mp3.read_bytes(), "reply.mp3", "audio/mpeg"


async def media_duration(path: Path) -> float:
    """Length of an audio or video file in seconds (needs ffprobe)."""
    proc = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path),
        stdout=asyncio.subprocess.PIPE,
    )
    out, _ = await proc.communicate()
    return float(json.loads(out)["format"]["duration"])
