"""Brief -> plan -> visuals + voiceover -> edited video."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Awaitable, Callable

from .config import MediaSettings, frame_size
from .director import Director, Production
from .editor import TRANSITION_SECONDS, assemble, make_segment
from .visuals import make_provider
from .voiceover import Voice, media_duration
from .youtube import Kit, Publisher

log = logging.getLogger(__name__)

Progress = Callable[[str], Awaitable[None]]


async def _quiet(_: str) -> None:
    return None


@dataclass
class Result:
    video: Path
    plan: Path
    production: Production
    credits_used: float = 0.0          # SuperCool credits, when SuperCool made it
    links: list[str] = field(default_factory=list)


def project_dir(settings: MediaSettings, title: str) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "video"
    path = Path(settings.output_dir) / f"{datetime.now():%Y%m%d-%H%M%S}-{slug}"
    path.mkdir(parents=True, exist_ok=True)
    return path


async def plan_video(brief: str, settings: MediaSettings | None = None, director: Director | None = None,
                     scenes: int | None = None, aspect: str | None = None) -> Production:
    s = settings or MediaSettings()
    director = director or Director(s.gemini_api_key, s.gemini_model)
    return await director.plan(brief, scenes or s.scenes, aspect or s.aspect)


async def youtube_kit(prod: Production, settings: MediaSettings | None = None, timed: bool = True,
                      publisher: Publisher | None = None) -> Kit:
    """Titles, description with chapters, and tags for a video made from this production."""
    s = settings or MediaSettings()
    return await (publisher or Publisher(s.gemini_api_key, s.gemini_model)).write(prod, timed)


async def render_video(prod: Production, settings: MediaSettings | None = None, provider=None,
                       voice: Voice | None = None, narrate: bool = True, progress: Progress = _quiet,
                       out_dir: Path | None = None) -> Result:
    s = settings or MediaSettings()
    size = frame_size(s.aspect)
    work = out_dir or project_dir(s, prod.title)
    plan_path = prod.save(work / "production.json")
    provider = provider or make_provider(s)
    voice = voice or Voice(s.narrator_voice)

    await progress(f"Preparing {len(prod.characters)} character reference(s)…")
    await provider.prepare(prod, work)

    async def one(i: int):
        scene = prod.scenes[i]
        audio = None
        if narrate and scene.narration.strip():
            audio = await voice.narrate(scene.narration, work / f"scene{i + 1:02d}.mp3")
            # never cut the narrator off; leave room for the transition
            scene.seconds = max(scene.seconds, await media_duration(audio) + TRANSITION_SECONDS + 0.4)
        visual = await provider.render(prod, scene, i + 1, work)
        seg = await make_segment(visual, audio, scene.seconds, size, work / f"seg{i + 1:02d}.mp4",
                                 zoom_in=i % 2 == 0)
        await progress(f"Scene {i + 1}/{len(prod.scenes)} done")
        return seg, scene.seconds

    try:
        done = await asyncio.gather(*(one(i) for i in range(len(prod.scenes))))
    finally:
        if hasattr(provider, "close"):
            await provider.close()

    await progress("Editing…")
    music = Path(s.music_path) if s.music_path and Path(s.music_path).is_file() else None
    video = await assemble([d[0] for d in done], [d[1] for d in done],
                           [sc.transition for sc in prod.scenes], work / "final.mp4", music)
    for f in work.glob("seg*.mp4"):
        f.unlink()
    return Result(video, plan_path, prod)


async def render_with_supercool(prod: Production, settings: MediaSettings | None = None,
                                progress: Progress = _quiet, out_dir: Path | None = None, client=None) -> Result:
    """Send the approved script to SuperCool and download the finished video."""
    from .supercool import SuperCool, brief_from_production

    s = settings or MediaSettings()
    work = out_dir or project_dir(s, prod.title)
    plan_path = prod.save(work / "production.json")
    sc = client or SuperCool(s.supercool_api_key)
    try:
        res = await sc.run(brief_from_production(prod, s.aspect), work, progress)
    finally:
        if client is None:
            await sc.close()
    if not res.videos:
        raise RuntimeError("SuperCool finished but sent back no video file.")
    return Result(res.videos[0], plan_path, prod, credits_used=res.credits_used, links=res.links)


async def make_video(brief: str, settings: MediaSettings | None = None, progress: Progress = _quiet,
                     **overrides) -> Result:
    """One call, brief to finished video. overrides: any MediaSettings field, e.g. aspect='16:9'."""
    s = replace(settings or MediaSettings(), **overrides)
    await progress("Writing the script…")
    prod = await plan_video(brief, s)
    await progress(prod.script())
    if s.engine == "supercool":
        return await render_with_supercool(prod, s, progress=progress)
    return await render_video(prod, s, progress=progress)
