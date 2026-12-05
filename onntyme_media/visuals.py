"""Visual providers: draw (or animate) one scene and save it to disk.

- CardProvider: free and offline. A styled title card per scene, for drafts and tests.
- FalProvider: AI images and image-to-video clips through fal.ai (pay per generation).
  Character consistency: each character gets one reference portrait, and every scene with
  that character is drawn by an edit model that is given those portraits.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import shutil
import textwrap
from pathlib import Path

import httpx

from .config import MediaSettings, frame_size
from .director import Production, Scene, shot_prompt

log = logging.getLogger(__name__)

PALETTE = ["0x1d3557", "0x3a0ca3", "0x7b2cbf", "0x9d0208", "0x2d6a4f", "0x14213d", "0x5f0f40"]


class ProviderError(RuntimeError):
    pass


async def run_ffmpeg(*args: str) -> None:
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args, stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate()
    if proc.returncode != 0:
        raise ProviderError(f"ffmpeg failed: {err.decode(errors='replace')[-800:]}")


class CardProvider:
    name = "cards"

    def __init__(self, aspect: str):
        self.size = frame_size(aspect)

    async def prepare(self, prod: Production, work: Path) -> None:
        return None

    async def render(self, prod: Production, scene: Scene, index: int, work: Path) -> Path:
        w, h = self.size
        out = work / f"scene{index:02d}.png"
        colour = PALETTE[int(hashlib.md5(prod.title.encode()).hexdigest(), 16) % len(PALETTE)]
        text_file = work / f"scene{index:02d}.txt"
        wrap = max(16, w // 34)
        text_file.write_text(f"{index}\n\n" + "\n".join(textwrap.wrap(scene.visual, wrap)[:10]))
        vf = (f"drawtext=textfile='{text_file}':fontcolor=white:fontsize={w // 26}:line_spacing=10:"
              f"x=(w-text_w)/2:y=(h-text_h)/2,vignette")
        try:
            await run_ffmpeg("-f", "lavfi", "-i", f"color=c={colour}:s={w}x{h}", "-vf", vf, "-frames:v", "1", str(out))
        except ProviderError:  # no font available: plain colour card
            await run_ffmpeg("-f", "lavfi", "-i", f"color=c={colour}:s={w}x{h}", "-frames:v", "1", str(out))
        return out


FAL_SIZES = {"9:16": "portrait_16_9", "16:9": "landscape_16_9", "1:1": "square_hd", "4:5": "portrait_4_3"}


class FalProvider:
    name = "fal"

    def __init__(self, settings: MediaSettings, http: httpx.AsyncClient | None = None):
        if not settings.fal_key:
            raise ProviderError("AI pictures need FAL_KEY (create one at https://fal.ai/dashboard/keys).")
        self.s = settings
        self.http = http or httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0))
        self.headers = {"Authorization": f"Key {settings.fal_key}"}
        self.refs: dict[str, str] = {}  # character name -> reference image URL

    async def run(self, model: str, payload: dict, poll_every: float = 3.0, max_wait: float = 900.0,
                  minimal: dict | None = None) -> dict:
        """Submit to fal's queue and wait for the result. If fal rejects the inputs (422) and a
        `minimal` payload is given, retry once with just that."""
        r = await self.http.post(f"https://queue.fal.run/{model}", json=payload, headers=self.headers)
        if r.status_code == 422 and minimal:
            log.warning("fal %s rejected %s; retrying with minimal inputs", model, r.text[:200])
            r = await self.http.post(f"https://queue.fal.run/{model}", json=minimal, headers=self.headers)
        if r.status_code >= 400:
            raise ProviderError(f"fal {model} rejected the request: {r.status_code} {r.text[:300]}")
        job = r.json()
        waited = 0.0
        while waited < max_wait:
            st = (await self.http.get(job["status_url"], headers=self.headers)).json()
            if st.get("status") == "COMPLETED":
                res = await self.http.get(job["response_url"], headers=self.headers)
                if res.status_code >= 400:
                    raise ProviderError(f"fal {model} failed: {res.text[:300]}")
                return res.json()
            await asyncio.sleep(poll_every)
            waited += poll_every
        raise ProviderError(f"fal {model} took longer than {max_wait:.0f}s")

    async def image(self, prompt: str, refs: list[str]) -> str:
        if refs and self.s.fal_edit_model:
            out = await self.run(self.s.fal_edit_model, {
                "prompt": prompt, "image_urls": refs, "aspect_ratio": self.s.aspect, "num_images": 1})
        else:
            out = await self.run(self.s.fal_image_model, {
                "prompt": prompt, "image_size": FAL_SIZES.get(self.s.aspect, "portrait_16_9"),
                "aspect_ratio": self.s.aspect, "num_images": 1})
        return out["images"][0]["url"]

    async def download(self, url: str, path: Path) -> Path:
        r = await self.http.get(url)
        r.raise_for_status()
        path.write_bytes(r.content)
        return path

    async def prepare(self, prod: Production, work: Path) -> None:
        """One neutral reference portrait per character, reused for every scene they appear in."""
        if not self.s.fal_edit_model:
            return

        async def portrait(c):
            url = await self.image(f"Character reference portrait, full body, plain neutral background. "
                                   f"{c.name}: {c.look}. Style: {prod.style}.", [])
            await self.download(url, work / f"ref_{_slug(c.name)}.png")
            return c.name, url

        self.refs = dict(await asyncio.gather(*(portrait(c) for c in prod.characters)))

    async def render(self, prod: Production, scene: Scene, index: int, work: Path) -> Path:
        refs = [self.refs[n] for n in scene.characters if n in self.refs]
        still_url = await self.image(shot_prompt(prod, scene), refs)
        still = await self.download(still_url, work / f"scene{index:02d}.png")
        if self.s.quality != "cinematic" or not self.s.fal_video_model:
            return still
        motion = f"{scene.visual} Camera: {scene.camera}. Style: {prod.style}."
        try:
            out = await self.run(self.s.fal_video_model, {
                "prompt": motion, "image_url": still_url, "duration": str(clip_seconds(scene.seconds)),
                "resolution": self.s.fal_video_resolution, "aspect_ratio": self.s.aspect,
            }, minimal={"prompt": motion, "image_url": still_url})
            return await self.download(out["video"]["url"], work / f"scene{index:02d}.mp4")
        except Exception as e:  # keep going with the still so the video still gets made
            log.warning("Clip for scene %s failed (%s); using the still", index, e)
            return still

    async def close(self) -> None:
        await self.http.aclose()


def clip_seconds(seconds: float) -> int:
    return int(min(max(round(seconds + 0.49), 4), 12))


def estimate_cost(prod: Production, s: MediaSettings) -> float:
    """Rough dollars for the AI visuals (script, voice and editing are free)."""
    if s.quality == "draft":
        return 0.0
    images = len(prod.scenes) + (len(prod.characters) if s.fal_edit_model else 0)
    cost = images * s.price_per_image
    if s.quality == "cinematic" and s.fal_video_model:
        cost += sum(clip_seconds(sc.seconds) for sc in prod.scenes) * s.price_per_video_second
    return round(cost, 2)


def _slug(text: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in text.lower()).strip("-")[:40] or "x"


def make_provider(settings: MediaSettings):
    if not shutil.which("ffmpeg"):
        raise ProviderError("ffmpeg is required.")
    if settings.quality == "draft":
        return CardProvider(settings.aspect)
    if settings.quality in ("standard", "cinematic"):
        return FalProvider(settings)
    raise ProviderError(f"Unknown quality {settings.quality!r}; use draft, standard or cinematic.")
