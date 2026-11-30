"""Voice every line of an episode with free Microsoft neural voices (edge-tts).

Audio is cached by (voice, rate, pitch, text), so re-running after a script
fix only re-voices the lines that changed. A line can be replaced by your own
recording or a paid AI voice: drop  episodes/<ep>/audio_override/<line-id>.mp3
(the id is shown in lines.json) and it is used instead.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import sys
from pathlib import Path

import edge_tts

from .common import FEMALE_VOICES, MALE_VOICES, cast_config, ffmpeg, save_json, show_config, ROOT


def ensure_cast(names: list[str]) -> dict:
    """Add any new character to cast.json with an unused voice."""
    cast = cast_config()
    used = {v.get("voice") for k, v in cast.items() if isinstance(v, dict)}
    pool = [v for pair in zip(MALE_VOICES, FEMALE_VOICES) for v in pair if v not in used]
    changed = False
    for name in names:
        if name not in cast:
            cast[name] = {"voice": pool.pop(0) if pool else MALE_VOICES[0], "look": "", "rate": "+0%", "pitch": "+0Hz"}
            changed = True
    if changed:
        save_json(ROOT / "cast.json", cast)
    return cast


def voice_for(speaker: str, cast: dict, show: dict) -> dict:
    if speaker == "ACTION":
        speaker = "NARRATOR"
    entry = cast.get(speaker) or {}
    return {
        "voice": entry.get("voice") or show.get("narrator_voice", "en-US-GuyNeural"),
        "rate": entry.get("rate", "+0%"),
        "pitch": entry.get("pitch", "+0Hz"),
    }


async def _speak(text: str, v: dict, out: Path, sem: asyncio.Semaphore) -> None:
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    async with sem:
        for attempt in range(8):
            try:
                tmp = out.with_suffix(".part.mp3")
                await edge_tts.Communicate(text, v["voice"], rate=v["rate"], pitch=v["pitch"], proxy=proxy).save(str(tmp))
                if tmp.stat().st_size == 0:
                    raise RuntimeError("empty audio")
                ffmpeg("-i", str(tmp), "-ar", "44100", "-ac", "1", str(out))
                tmp.unlink(missing_ok=True)
                return
            except Exception as exc:  # network hiccups / rate limits
                if attempt == 7:
                    raise RuntimeError(f"voice failed for: {text[:60]!r}: {exc}") from exc
                await asyncio.sleep(3 * (attempt + 1))


def voice_episode(episode: dict, ep_dir: Path) -> list[dict]:
    """Returns a flat list of spoken lines with their audio files."""
    show, cast = show_config(), cast_config()
    cache = ROOT / ".cache" / "tts"
    cache.mkdir(parents=True, exist_ok=True)
    override_dir = ep_dir / "audio_override"
    jobs, spoken = [], []
    for si, scene in enumerate(episode["scenes"], 1):
        for li, line in enumerate(scene["lines"], 1):
            if line["speaker"] == "ACTION" and not show.get("narrate_action"):
                continue
            line_id = f"s{si:02d}_l{li:03d}"
            v = voice_for(line["speaker"], cast, show)
            override = next(iter(sorted(override_dir.glob(f"{line_id}.*"))), None) if override_dir.exists() else None
            key = hashlib.sha1(f"{v}|{line['text']}".encode()).hexdigest()[:16]
            path = override or cache / f"{key}.wav"
            if not override and not path.exists():
                jobs.append((line["text"], v, path))
            spoken.append({"id": line_id, "scene": si, "speaker": line["speaker"], "text": line["text"], "audio": str(path)})

    async def go():
        sem = asyncio.Semaphore(3)
        await asyncio.gather(*(_speak(t, v, p, sem) for t, v, p in jobs))

    if jobs:
        print(f"  voicing {len(jobs)} new lines (free voices)...", flush=True)
        asyncio.run(go())
    save_json(ep_dir / "lines.json", spoken)
    return spoken


async def _list():
    for v in await edge_tts.list_voices(proxy=os.environ.get("HTTPS_PROXY")):
        if v["Locale"].startswith("en-"):
            print(f"{v['ShortName']:32} {v['Gender']:7} {', '.join(v.get('VoiceTag', {}).get('VoicePersonalities', []))}")


if __name__ == "__main__":
    if "--list" in sys.argv:
        asyncio.run(_list())
