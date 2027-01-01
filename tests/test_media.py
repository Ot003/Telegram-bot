import asyncio
import json
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from onntyme_media.config import MediaSettings
from onntyme_media.director import Director, Production, shot_prompt
from onntyme_media.editor import join_filter
from onntyme_media.pipeline import plan_video, render_video
from onntyme_media.visuals import CardProvider, FalProvider

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")

PLAN = {
    "title": "Night Run", "style": "neon noir",
    "characters": [{"name": "Mara", "look": "short silver hair, black raincoat"}],
    "scenes": [
        {"narration": "One hour left.", "visual": "Mara runs down an alley", "camera": "tracking",
         "characters": ["Mara"], "seconds": 3, "transition": "Dissolve"},
        {"narration": "", "visual": "A glowing door", "camera": "push-in", "characters": [],
         "seconds": 40, "transition": "teleport"},
    ],
}


class FakeModels:
    def __init__(self):
        self.calls = []

    async def generate_content(self, model, contents, config):
        self.calls.append(contents)
        return type("R", (), {"parsed": None, "text": json.dumps(PLAN)})()


class FakeClient:
    def __init__(self):
        self.aio = type("A", (), {"models": FakeModels()})()


def test_plan_is_normalised():
    client = FakeClient()
    prod = asyncio.run(plan_video("a chase", MediaSettings(), Director("", "m", client=client), scenes=2))
    assert "a chase" in client.aio.models.calls[0] and "exactly 2 scenes" in client.aio.models.calls[0]
    assert prod.scenes[0].transition == "dissolve"
    assert prod.scenes[1].transition == "dissolve"   # unknown -> dissolve
    assert prod.scenes[1].seconds == 10.0             # clamped
    assert "silver hair" in shot_prompt(prod, prod.scenes[0])
    assert "silver hair" not in shot_prompt(prod, prod.scenes[1])


def test_join_filter_offsets():
    graph, v, a = join_filter([4, 5, 3], ["dissolve", "cut"], td=0.5)
    assert "xfade=transition=fade:duration=0.5:offset=3.500" in graph
    assert "concat=n=2:v=1:a=0" in graph and v == "[v2]" and a == "[a2]"


class ToneVoice:
    """Stands in for edge-tts: a 1.5 s tone."""
    async def narrate(self, text, out_path: Path):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=1.5", str(out_path)],
                       check=True)
        return out_path


@needs_ffmpeg
def test_render_with_cards_and_narration(tmp_path):
    prod = Production.model_validate(PLAN)
    prod.scenes[1].seconds = 3
    s = replace(MediaSettings(), aspect="16:9", music_path="", output_dir=str(tmp_path))
    result = asyncio.run(render_video(prod, s, provider=CardProvider("16:9"), voice=ToneVoice()))
    probe = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=width,height,codec_type",
         "-of", "json", str(result.video)], capture_output=True, check=True).stdout)
    assert {st["codec_type"] for st in probe["streams"]} == {"video", "audio"}
    assert probe["streams"][0]["width"] == 1280
    assert abs(float(probe["format"]["duration"]) - (3 + 3 - 0.6)) < 0.3
    assert Production.load(result.plan).title == "Night Run"


@needs_ffmpeg
def test_hard_cut_then_transition_renders(tmp_path):
    from onntyme_media.voiceover import media_duration
    from onntyme_media.youtube import chapters
    scene = {"narration": "", "visual": "x", "camera": "wide", "characters": [], "seconds": 10}
    prod = Production.model_validate({"title": "Mix", "style": "s", "characters": [], "scenes": [
        {**scene, "transition": t} for t in ("dissolve", "cut", "iris", "cut")]})
    s = replace(MediaSettings(), music_path="", output_dir=str(tmp_path))
    result = asyncio.run(render_video(prod, s, provider=CardProvider("9:16"), voice=ToneVoice()))
    assert abs(asyncio.run(media_duration(result.video)) - (40 - 2 * 0.6)) < 0.3
    # starts 0, 9.4, 19.4, 28.8 of 38.8 s: B and D fall under 10 s, and YouTube ignores two chapters
    assert chapters(result.production, list("ABCD")) == []


def test_fal_queue_and_character_refs(tmp_path):
    posted = []

    def handler(req: httpx.Request):
        url = str(req.url)
        if req.method == "POST":
            body = json.loads(req.content)
            posted.append((url.split("queue.fal.run/")[1], body))
            n = len(posted)
            return httpx.Response(200, json={"status_url": f"https://q/{n}/status", "response_url": f"https://q/{n}"})
        if url.endswith("/status"):
            return httpx.Response(200, json={"status": "COMPLETED"})
        if url.startswith("https://q/"):
            return httpx.Response(200, json={"images": [{"url": f"https://img/{url[-1]}.png"}]})
        return httpx.Response(200, content=b"png")

    s = replace(MediaSettings(), fal_key="k", fal_video_model="", fal_edit_model="edit/model")
    fal = FalProvider(s, http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    prod = Production.model_validate(PLAN)

    async def go():
        await fal.prepare(prod, tmp_path)
        return await fal.render(prod, prod.scenes[0], 1, tmp_path)

    out = asyncio.run(go())
    assert out.read_bytes() == b"png"
    assert posted[0][0] == s.fal_image_model                   # reference portrait
    assert posted[1] == ("edit/model", posted[1][1]) and posted[1][1]["image_urls"] == ["https://img/1.png"]


def test_cost_estimate_by_quality():
    from onntyme_media.visuals import estimate_cost
    prod = Production.model_validate(PLAN)  # 2 scenes (3 s, 40 s), 1 character
    s = replace(MediaSettings(), price_per_image=0.04, price_per_video_second=0.25, fal_edit_model="e")
    assert estimate_cost(prod, replace(s, quality="draft")) == 0
    assert estimate_cost(prod, replace(s, quality="standard")) == 0.12
    assert estimate_cost(prod, replace(s, quality="cinematic", fal_video_model="v")) == round(0.12 + (4 + 12) * 0.25, 2)


def test_failed_clip_falls_back_to_still(tmp_path):
    def handler(req: httpx.Request):
        url = str(req.url)
        if req.method == "POST":
            if "video" in url:
                return httpx.Response(500, text="boom")
            return httpx.Response(200, json={"status_url": "https://q/1/status", "response_url": "https://q/1"})
        if url.endswith("/status"):
            return httpx.Response(200, json={"status": "COMPLETED"})
        if url == "https://q/1":
            return httpx.Response(200, json={"images": [{"url": "https://img/1.png"}]})
        return httpx.Response(200, content=b"png")

    s = replace(MediaSettings(), fal_key="k", quality="cinematic", fal_edit_model="", fal_video_model="video/model")
    fal = FalProvider(s, http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    prod = Production.model_validate(PLAN)
    out = asyncio.run(fal.render(prod, prod.scenes[0], 1, tmp_path))
    assert out.suffix == ".png"


def test_direct_then_go(tmp_path):
    from assistant.bot import Bot
    from assistant.config import Settings
    from assistant.storage import Storage

    sent = []

    class TG:
        async def send_text(self, chat_id, text, reply_to=None):
            sent.append(text)

        async def send_typing(self, *a):
            pass

    class StubBrain:
        partner = None

    bot = Bot(replace(Settings(), anthropic_api_key=""), storage=Storage(str(tmp_path / "db.sqlite")),
              telegram=TG(), brain=StubBrain())

    async def go():
        import onntyme_media
        async def fake_plan(brief, ms):
            return Production.model_validate(PLAN)
        onntyme_media.plan_video, orig = fake_plan, onntyme_media.plan_video
        try:
            await bot.handle_command(1, "/quality draft")
            await bot.plan_video(1, "a chase")
        finally:
            onntyme_media.plan_video = orig

    asyncio.run(go())
    assert 1 in bot._pending_videos
    assert any("Night Run" in t for t in sent) and any("free" in t and "/go" in t for t in sent)
