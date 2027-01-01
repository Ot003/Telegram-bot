import asyncio
import json
from dataclasses import replace

from onntyme_media.config import MediaSettings
from onntyme_media.director import Production
from onntyme_media.pipeline import youtube_kit
from onntyme_media.youtube import Draft, Publisher, build_kit, chapters, check_tags, check_titles


def make_prod(lengths, transition="dissolve"):
    return Production.model_validate({
        "title": "Night <Run>", "style": "noir", "characters": [],
        "scenes": [{"narration": "Go.", "visual": "street", "camera": "wide", "characters": [],
                    "seconds": s, "transition": transition} for s in lengths]})


DRAFT = {"titles": ["One Last Race", "one last race", "x" * 101, "WATCH THIS RACE NOW", "How I <Won>"],
         "description": "A <b>race</b> film.", "tags": ["street racing", "#cars, fast"],
         "hashtags": ["#racing", "short film", "cars", "extra"], "scene_names": ["Start", "Chase", "Crash", "End"]}


class Client:
    def __init__(self):
        self.prompts = []
        self.aio = type("A", (), {"models": self})()

    async def generate_content(self, model, contents, config):
        self.prompts.append(contents)
        return type("R", (), {"parsed": None, "text": json.dumps(DRAFT)})()


def test_titles_drop_refused_and_put_weak_last():
    assert check_titles(DRAFT["titles"]) == ["One Last Race", "How I Won", "WATCH THIS RACE NOW"]


def test_tags_stay_within_youtubes_limit():
    tags = check_tags(["a b"] + [f"tag number {i:03d}" for i in range(60)] + ["a B"])
    assert tags[0] == "a b" and tags.count("a b") == 1 and "a B" not in tags
    assert sum(len(t) + 2 for t in tags) + len(tags) - 1 <= 500


def test_chapters_use_overlapping_scene_times():
    names = ["A", "B", "C"]
    # each dissolve overlaps 0.6 s; hard cuts don't
    assert chapters(make_prod([12, 12, 12]), names) == [(0, "A"), (11, "B"), (22, "C")]
    assert chapters(make_prod([12, 12, 12], "cut"), names) == [(0, "A"), (12, "B"), (24, "C")]


def test_short_scenes_merge_and_tiny_videos_get_none():
    found = chapters(make_prod([6] * 8, "cut"), list("ABCDEFGH"))
    assert found == [(0, "A"), (12, "C"), (24, "E"), (36, "G")]
    assert chapters(make_prod([5] * 5), list("ABCDE")) == []
    assert chapters(make_prod([12] * 3), ["only one"]) == []


def test_description_is_clean_and_capped():
    draft = Draft.model_validate({**DRAFT, "description": "y" * 6000})
    kit = build_kit(make_prod([12] * 4, "cut"), draft)
    assert len(kit.description) == 5000
    assert kit.description.endswith("0:00 Start\n0:12 Chase\n0:24 Crash\n0:36 End\n\n#racing #shortfilm #cars")
    assert "0:00" not in build_kit(make_prod([12] * 4), draft, timed=False).description


def make_bot(tmp_path):
    from assistant.bot import Bot
    from assistant.config import Settings
    from assistant.storage import Storage

    class TG:
        sent = []
        videos = []

        async def send_text(self, chat_id, text, reply_to=None):
            self.sent.append(text)

        async def send_typing(self, *a):
            pass

        async def send_video(self, chat_id, path, caption=""):
            self.videos.append(caption)

    tg = TG()
    tg.sent, tg.videos = [], []
    bot = Bot(replace(Settings(), anthropic_api_key=""), storage=Storage(str(tmp_path / "db.sqlite")),
              telegram=tg, brain=type("B", (), {"partner": None})())
    return bot, tg


async def send(bot, text):
    assert await bot.handle_command(1, text)
    await asyncio.gather(*bot._tasks)


def test_youtube_after_go_survives_restart(tmp_path, monkeypatch):
    import onntyme_media
    from onntyme_media.pipeline import Result

    client = Client()
    video = tmp_path / "final.mp4"
    video.write_bytes(b"v")

    async def fake_render(prod, ms, progress=None):
        for s in prod.scenes:
            s.seconds = 12   # narration made every scene longer
        return Result(video, video, prod)

    async def kit(prod, ms, timed):
        return await youtube_kit(prod, MediaSettings(), timed, Publisher("", "m", client=client))

    monkeypatch.setattr(onntyme_media, "render_video", fake_render)
    monkeypatch.setattr(onntyme_media, "youtube_kit", kit)
    bot, tg = make_bot(tmp_path)
    bot.storage.set_setting(1, "media_engine", "onntyme")
    bot._pending_videos[1] = make_prod([3] * 4, "cut")

    async def first():
        await send(bot, "/go")

    asyncio.run(first())
    assert tg.videos == ["Night <Run>"] and "/youtube" in tg.sent[-1]

    bot, tg = make_bot(tmp_path)   # same database, new process

    async def second():
        await send(bot, "/youtube")

    asyncio.run(second())
    out = "\n".join(tg.sent)
    assert "exactly 4 names" in client.prompts[0]
    assert "Night &lt;Run&gt;" in out and "<code>One Last Race</code>" in out
    assert "0:12 Chase" in out and "#racing" in out and "street racing" in out


def test_youtube_without_a_video(tmp_path):
    bot, tg = make_bot(tmp_path)

    async def go():
        await send(bot, "/youtube")

    asyncio.run(go())
    assert "/direct" in tg.sent[0]
