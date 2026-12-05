"""SuperCool engine: hand the whole video to SuperCool's agent (https://supercool.com/docs/api).

SuperCool writes, generates and edits by itself. We send it our approved script so the result
follows what you signed off on, wait for the work to finish, and download the video.
Credits come from your SuperCool account (the API counts them in hundredths).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

import httpx

from .director import Production

log = logging.getLogger(__name__)

API = "https://api.supercool.com/v1"
Progress = Callable[[str], Awaitable[None]]


async def _quiet(_: str) -> None:
    return None


class SuperCoolError(RuntimeError):
    pass


class NeedsInput(SuperCoolError):
    """SuperCool asked a question. Answer with SuperCool.send(answer); it continues the same work."""

    def __init__(self, question: str, message: dict):
        super().__init__(question)
        self.question = question
        self.message = message


@dataclass
class SuperCoolResult:
    files: list[Path]
    message: dict
    credits_used: float = 0.0  # in the units the app shows
    links: list[str] = field(default_factory=list)  # chats in the SuperCool app

    @property
    def videos(self) -> list[Path]:
        return [f for f in self.files if f.suffix.lower() in (".mp4", ".mov", ".webm", ".m4v")]


def brief_from_production(prod: Production, aspect: str) -> str:
    """Our approved script, written as instructions SuperCool's agent can follow exactly."""
    lines = [
        f"Make a finished, narrated {aspect} video titled \"{prod.title}\". Follow this script exactly: "
        f"same scenes, order, narration and characters. Do not ask questions; make reasonable choices.",
        f"Visual style for every shot: {prod.style}.",
    ]
    if prod.characters:
        lines.append("Characters (keep each one looking identical in every scene):")
        lines += [f"- {c.name}: {c.look}" for c in prod.characters]
    for i, s in enumerate(prod.scenes, 1):
        lines.append(f"Scene {i} (~{s.seconds:g}s, {s.camera}). Shows: {s.visual} "
                     f"Voiceover: \"{s.narration}\" Transition to next: {s.transition}.")
    lines.append("Deliver one MP4 with the voiceover, music and the transitions above.")
    return "\n".join(lines)


class SuperCool:
    def __init__(self, api_key: str, http: httpx.AsyncClient | None = None):
        if not api_key:
            raise SuperCoolError("Set SUPERCOOL_API_KEY (create one at https://supercool.com/dashboard#api).")
        self.http = http or httpx.AsyncClient(timeout=httpx.Timeout(90.0, connect=15.0))
        self.headers = {"Authorization": f"Bearer {api_key}"}

    async def _request(self, method: str, path: str, **kw) -> dict:
        for attempt in range(5):
            r = await self.http.request(method, f"{API}{path}", headers={**self.headers, **kw.pop("headers", {})}, **kw)
            if r.status_code in (429, 500, 502, 503) and attempt < 4:
                await asyncio.sleep(float(r.headers.get("Retry-After", 2 ** attempt)))
                continue
            if r.status_code >= 400:
                try:
                    err = r.json().get("error", {})
                    detail = err.get("message") or err.get("code") or r.text
                except ValueError:
                    detail = r.text
                raise SuperCoolError(f"SuperCool {r.status_code}: {str(detail)[:300]}")
            return r.json()
        raise SuperCoolError("SuperCool kept refusing the request; try again later.")

    async def credits(self) -> float:
        """Credits available now, in the units the SuperCool app shows."""
        me = await self._request("GET", "/me")
        return float(me.get("credits", 0)) / 100

    async def send(self, message: str) -> dict:
        return await self._request("POST", "/messages", json={"message": message[:20000]},
                                   headers={"Idempotency-Key": str(uuid.uuid4())})

    async def follow(self, msg: dict, progress: Progress = _quiet, max_wait: float = 3 * 3600) -> dict:
        """Long-poll a message until it is final (or waiting for credits)."""
        waited, last = 0.0, None
        while not msg.get("final"):
            if msg.get("resume") == "add_credits":
                raise SuperCoolError(f"SuperCool is out of credits. Add some before {msg.get('resume_by')} "
                                     "and the work resumes by itself.")
            state = ", ".join(f"{j.get('title', 'job')}: {j.get('status')}" for j in msg.get("jobs", []))
            if state and state != last:
                await progress(state)
                last = state
            if waited >= max_wait:
                raise SuperCoolError(f"SuperCool is still working after {max_wait / 60:.0f} minutes.")
            msg = await self._request("GET", f"/messages/{msg['id']}", params={"wait": 30})
            waited += 30
        return msg

    async def _save(self, url: str, path: Path) -> bool:
        async with self.http.stream("GET", url, follow_redirects=True, timeout=600) as r:
            if r.status_code in (403, 404, 410, 412):
                return False
            r.raise_for_status()
            with path.open("wb") as out:
                async for chunk in r.aiter_bytes(1 << 20):
                    out.write(chunk)
        return True

    async def download(self, msg: dict, out_dir: Path) -> list[Path]:
        files = msg.get("files") or [f for j in msg.get("jobs", []) for f in j.get("files", [])]
        saved = []
        for f in files:
            if not f.get("url"):
                continue
            path = out_dir / Path(f.get("name") or f"file{len(saved)}").name
            if not await self._save(f["url"], path):
                if not f.get("file_id"):
                    raise SuperCoolError(f"Couldn't download {path.name} from SuperCool.")
                fresh = await self._request("GET", f"/files/{f['file_id']}")  # link expired: get a new one
                if not await self._save(fresh["url"], path):
                    raise SuperCoolError(f"Couldn't download {path.name} from SuperCool.")
            saved.append(path)
        return saved

    async def run(self, message: str, out_dir: Path, progress: Progress = _quiet) -> SuperCoolResult:
        """Send a message, wait for the work, download what it made."""
        msg = await self.follow(await self.send(message), progress)
        return await self.finish(msg, out_dir)

    async def answer(self, text: str, out_dir: Path, progress: Progress = _quiet) -> SuperCoolResult:
        """Reply to a question SuperCool asked; it carries on with the same work."""
        return await self.run(text, out_dir, progress)

    async def finish(self, msg: dict, out_dir: Path) -> SuperCoolResult:
        status = msg.get("status")
        if status == "needs_input":
            raise NeedsInput(msg.get("question") or msg.get("reply") or "SuperCool has a question.", msg)
        files = await self.download(msg, out_dir) if status in ("completed", "partial") else []
        if not files:
            reason = msg.get("reason") or status
            raise SuperCoolError(f"SuperCool finished without a video ({reason}). "
                                 f"{(msg.get('reply') or '')[:300]}".strip())
        return SuperCoolResult(files, msg, float(msg.get("credits_used", 0)) / 100,
                               [j["link"] for j in msg.get("jobs", []) if j.get("link")])

    async def close(self) -> None:
        await self.http.aclose()
