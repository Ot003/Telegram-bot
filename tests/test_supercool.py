import asyncio
import json

import httpx
import pytest

from onntyme_media.director import Production
from onntyme_media.supercool import NeedsInput, SuperCool, SuperCoolError, brief_from_production

PLAN = {"title": "Night Run", "style": "neon noir",
        "characters": [{"name": "Mara", "look": "short silver hair, black raincoat"}],
        "scenes": [{"narration": "One hour left.", "visual": "Mara runs", "camera": "tracking",
                    "characters": ["Mara"], "seconds": 4, "transition": "dissolve"}]}

FILE = {"file_id": "w1/ad.mp4", "name": "ad.mp4", "kind": "video", "content_type": "video/mp4",
        "url": "https://api.supercool.sh/api/v1/files/s/old"}


def client(final: dict, stale_link=False):
    calls = []

    def handler(req: httpx.Request):
        url, calls_ = str(req.url), calls
        calls_.append((req.method, url, req.headers.get("authorization"), req.headers.get("idempotency-key")))
        if req.method == "POST" and url.endswith("/v1/messages"):
            body = json.loads(req.content)
            calls_.append(("BODY", body["message"]))
            return httpx.Response(201, json={"id": "msg_1", "status": "processing", "final": False,
                                             "jobs": [{"title": "Ad", "status": "running"}]})
        if "/v1/messages/msg_1" in url:
            assert "wait=30" in url
            return httpx.Response(200, json=final)
        if url.endswith("/s/old"):
            return httpx.Response(412 if stale_link else 200, content=b"MP4")
        if url.endswith("/v1/files/w1/ad.mp4"):
            return httpx.Response(200, json={**FILE, "url": "https://api.supercool.sh/api/v1/files/s/new"})
        if url.endswith("/s/new"):
            return httpx.Response(200, content=b"FRESH")
        if url.endswith("/v1/me"):
            return httpx.Response(200, json={"credits": 1840})
        return httpx.Response(404, json={"error": {"code": "not_found"}})

    return SuperCool("sc_key_x", http=httpx.AsyncClient(transport=httpx.MockTransport(handler))), calls


def test_brief_carries_the_approved_script():
    brief = brief_from_production(Production.model_validate(PLAN), "9:16")
    assert "Night Run" in brief and "silver hair" in brief and "One hour left." in brief and "9:16" in brief


def test_run_downloads_video(tmp_path):
    final = {"id": "msg_1", "status": "completed", "final": True, "files": [FILE], "credits_used": 4250,
             "jobs": [{"title": "Ad", "status": "completed", "link": "https://supercool.com/chat/w1"}]}
    sc, calls = client(final)
    seen = []

    async def progress(s):
        seen.append(s)

    res = asyncio.run(sc.run("make an ad", tmp_path, progress))
    assert res.videos[0].read_bytes() == b"MP4"
    assert res.credits_used == 42.5 and res.links == ["https://supercool.com/chat/w1"]
    assert calls[0][2] == "Bearer sc_key_x" and calls[0][3]  # idempotency key sent
    assert seen == ["Ad: running"]
    assert asyncio.run(sc.credits()) == 18.4


def test_expired_link_is_refreshed(tmp_path):
    sc, _ = client({"id": "msg_1", "status": "completed", "final": True, "files": [FILE]}, stale_link=True)
    assert asyncio.run(sc.run("x", tmp_path)).videos[0].read_bytes() == b"FRESH"


def test_question_is_raised(tmp_path):
    sc, _ = client({"id": "msg_1", "status": "needs_input", "final": True, "question": "Vertical or square?"})
    with pytest.raises(NeedsInput, match="Vertical or square"):
        asyncio.run(sc.run("x", tmp_path))


def test_out_of_credits(tmp_path):
    sc, _ = client({"id": "msg_1", "status": "blocked", "reason": "out_of_credits", "final": False,
                    "resume": "add_credits", "resume_by": "tomorrow"})
    with pytest.raises(SuperCoolError, match="out of credits"):
        asyncio.run(sc.run("x", tmp_path))
