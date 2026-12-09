import asyncio

import pytest
from anthropic.types.beta import BetaMessage

from assistant.bot import Bot
from assistant.brain import Brain
from assistant.claude_brain import ClaudeBrain, wake_word
from assistant.config import Settings
from assistant.storage import Storage

from test_assistant import FakeClient, FakeTelegram, make_response


def claude_msg(content, stop="end_turn"):
    return BetaMessage.model_validate({
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
        "content": content, "stop_reason": stop, "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 5}})


class FakeAnthropic:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        msgs = type("M", (), {})()
        msgs.create = self._create
        self.beta = type("B", (), {})()
        self.beta.messages = msgs

    async def _create(self, **kw):
        self.calls.append(kw)
        return self.responses.pop(0)


@pytest.mark.parametrize("text,who,rest", [
    ("003, what's the weather", "003", "what's the weather"),
    ("Hey 003 find me an apartment", "003", "find me an apartment"),
    ("Double O three. Remind me at 5", "003", "Remind me at 5"),
    ("zero zero three", "003", ""),
    ("OnnTyme, add milk", "onntyme", "add milk"),
    ("On time. What's on my list?", "onntyme", "What's on my list?"),
    ("hey on time what's up", "onntyme", "what's up"),
    ("On time for dinner?", None, "On time for dinner?"),
    ("I owe 003 dollars", None, "I owe 003 dollars"),
])
def test_wake_words(text, who, rest):
    assert wake_word(text) == (who, rest)


@pytest.fixture
def settings(tmp_path):
    return Settings(telegram_token="x", db_path=str(tmp_path / "c.db"), default_timezone="America/Chicago",
                    allowed_user_ids={42}, anthropic_api_key="k", assistant_name="OnnTyme")


def msg(text, uid=1):
    return {"update_id": uid, "message": {"message_id": uid, "chat": {"id": 42}, "from": {"id": 42,
            "first_name": "O"}, "text": text}}


def test_003_uses_shared_tools_and_hands_back(settings):
    storage = Storage(settings.db_path)
    tg = FakeTelegram()
    gemini = FakeClient([make_response([{"text": "Milk's on the list too."}])])
    brain = Brain(settings, storage, client=gemini)
    fake = FakeAnthropic([
        claude_msg([{"type": "thinking", "thinking": "", "signature": "sig"},
                    {"type": "tool_use", "id": "t1", "name": "add_task", "input": {"title": "Call landlord"}}],
                   stop="tool_use"),
        claude_msg([{"type": "text", "text": "Added it."}]),
    ])
    claude = ClaudeBrain(settings, storage, brain, client=fake)
    bot = Bot(settings, storage=storage, telegram=tg, brain=brain, claude=claude)

    asyncio.run(bot.handle_update(msg("003, add call landlord to my list")))
    assert tg.sent[-1][1] == "<b>003:</b> Added it."
    assert storage.list_tasks(42)[0]["title"] == "Call landlord"
    # thinking block and tool result were sent back unchanged on the second call
    second = fake.calls[1]["messages"]
    assert second[1]["content"][0]["signature"] == "sig"
    assert second[2]["content"][0] == {"type": "tool_result", "tool_use_id": "t1", "content": "Added task #1."}
    assert fake.calls[0]["fallbacks"] == "default" and fake.calls[0]["model"] == "claude-opus-5-5"
    tool_names = {t["name"] for t in fake.calls[0]["tools"]}
    assert {"add_task", "search_rentals", "web_search", "web_fetch"} <= tool_names and "ask_003" not in tool_names

    # still talking to 003 without saying the name? yes: sticky
    assert storage.get_setting(42, "active_assistant") == "003"
    # "OnnTyme," switches back, and OnnTyme hears what 003 did
    asyncio.run(bot.handle_update(msg("OnnTyme, also add milk", 2)))
    assert tg.sent[-1][1] == "Milk's on the list too."
    first_turn = gemini.aio.models.calls[0]["contents"][0]["parts"][0]["text"]
    assert "talked to 003" in first_turn and "Added it." in first_turn


def test_003_without_key_stays_with_onntyme(settings):
    from dataclasses import replace
    settings = replace(settings, anthropic_api_key="")
    storage = Storage(settings.db_path)
    tg = FakeTelegram()
    bot = Bot(settings, storage=storage, telegram=tg, brain=Brain(settings, storage, client=FakeClient([])))
    assert bot.claude is None
    asyncio.run(bot.handle_update(msg("003")))
    assert "ANTHROPIC_API_KEY" in tg.sent[-1][1]
    assert storage.get_setting(42, "active_assistant") == "onntyme"


def test_phone_turn_uses_003_and_mirrors_to_telegram(settings):
    storage = Storage(settings.db_path)
    tg = FakeTelegram()
    brain = Brain(settings, storage, client=FakeClient([]))
    fake = FakeAnthropic([claude_msg([{"type": "text", "text": "Done, <b>milk</b> is on your list."}])])
    bot = Bot(settings, storage=storage, telegram=tg, brain=brain,
              claude=ClaudeBrain(settings, storage, brain, client=fake))
    reply = asyncio.run(bot.phone_turn("003 add milk to my list"))
    assert reply == "Done, <b>milk</b> is on your list."
    said = fake.calls[0]["messages"][0]["content"]
    assert "voice message" in said[0]["text"] and said[1]["text"].endswith("add milk to my list")
    assert "003 add" not in said[1]["text"]
    assert tg.sent[-1][0] == 42 and "add milk to my list" in tg.sent[-1][1]


def test_phone_endpoint_needs_the_key(settings, monkeypatch):
    from dataclasses import replace
    from fastapi.testclient import TestClient
    import main

    monkeypatch.setattr(main, "settings", replace(settings, phone_api_key="sekret"))

    class FakeBot:
        async def phone_turn(self, text, device):
            return f"<b>Heard</b> {text} on {device}"

    monkeypatch.setattr(main, "bot", FakeBot())
    client = TestClient(main.app)  # no lifespan: not used as a context manager
    assert client.post("/api/003", json={"text": "hi"}).status_code == 401
    assert client.post("/api/003", json={"text": "hi"}, headers={"Authorization": "Bearer nope"}).status_code == 401
    r = client.post("/api/003", json={"text": "hi", "device": "iPhone"}, headers={"Authorization": "Bearer sekret"})
    assert r.status_code == 200
    assert r.json() == {"reply": "Heard hi on iPhone", "reply_html": "<b>Heard</b> hi on iPhone"}


def test_phone_turn_without_claude_uses_gemini(settings):
    from dataclasses import replace
    settings = replace(settings, anthropic_api_key="", allowed_user_ids=set())
    storage = Storage(settings.db_path)
    tg = FakeTelegram()
    gemini = FakeClient([make_response([{"text": "Hi from OnnTyme."}])])
    bot = Bot(settings, storage=storage, telegram=tg, brain=Brain(settings, storage, client=gemini))
    assert bot.phone_chat_id() == -3  # nobody has messaged the bot yet: phone-only chat, no mirror
    assert asyncio.run(bot.phone_turn("hello")) == "Hi from OnnTyme."
    assert tg.sent == []
    storage.set_setting(0, "owner_chat_id", "77")
    assert bot.phone_chat_id() == 77
