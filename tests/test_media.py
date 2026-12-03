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
