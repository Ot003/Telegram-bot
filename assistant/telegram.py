"""Thin async client for the Telegram Bot API."""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx

log = logging.getLogger(__name__)

ALLOWED_UPDATES = ["message", "callback_query"]  # callback_query = taps on inline buttons
MAX_MESSAGE_LEN = 4000  # Telegram's hard limit is 4096


def split_message(text: str, limit: int = MAX_MESSAGE_LEN) -> list[str]:
    """Split long text on paragraph/line boundaries so each piece fits in one message."""
    chunks: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        chunks.append(text)
    return chunks


def strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").replace("&quot;", '"')


class TelegramError(RuntimeError):
    pass


class Telegram:
    def __init__(self, token: str):
        self.base = f"https://api.telegram.org/bot{token}"
        self.file_base = f"https://api.telegram.org/file/bot{token}"
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0))

    async def close(self) -> None:
        await self.http.aclose()

    async def call(self, method: str, timeout: float | None = None, files: dict | None = None, **params: Any) -> Any:
        kwargs: dict[str, Any] = {}
        if timeout is not None:
            kwargs["timeout"] = timeout
        if files:
            resp = await self.http.post(f"{self.base}/{method}", data=params, files=files, **kwargs)
        else:
            resp = await self.http.post(f"{self.base}/{method}", json=params, **kwargs)
        data = resp.json()
        if not data.get("ok"):
            raise TelegramError(f"{method} failed: {data.get('description')}")
        return data["result"]

    async def send_text(self, chat_id: int, text: str, reply_to: int | None = None,
                        buttons: list[list[tuple[str, str]]] | None = None) -> None:
        """Send text as Telegram HTML; fall back to plain text if the markup is rejected.

        buttons: rows of (label, callback_data), attached to the last piece of the message.
        """
        chunks = split_message(text or "…")
        for i, chunk in enumerate(chunks):
            params: dict[str, Any] = {"chat_id": chat_id, "text": chunk, "parse_mode": "HTML",
                                      "link_preview_options": {"is_disabled": True}}
            if reply_to and i == 0:
                params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
            if buttons and i == len(chunks) - 1:
                params["reply_markup"] = {"inline_keyboard": [
                    [{"text": label, "callback_data": data} for label, data in row] for row in buttons]}
            try:
                await self.call("sendMessage", **params)
            except TelegramError as e:
                log.info("HTML send failed (%s); retrying as plain text", e)
                params.pop("parse_mode")
                params["text"] = strip_html(chunk)
                await self.call("sendMessage", **params)

    async def send_typing(self, chat_id: int, action: str = "typing") -> None:
        try:
            await self.call("sendChatAction", chat_id=chat_id, action=action)
        except Exception:  # cosmetic only
            pass

    async def send_voice(self, chat_id: int, audio: bytes, filename: str, mime: str) -> None:
        method, field = ("sendVoice", "voice") if mime == "audio/ogg" else ("sendAudio", "audio")
        await self.call(method, files={field: (filename, audio, mime)}, chat_id=str(chat_id))

    async def send_video(self, chat_id: int, path: str, caption: str = "") -> None:
        with open(path, "rb") as f:
            await self.call("sendVideo", timeout=300, files={"video": ("video.mp4", f, "video/mp4")},
                            chat_id=str(chat_id), caption=caption[:1000], supports_streaming="true")

    async def send_document(self, chat_id: int, path: str, filename: str, caption: str = "") -> None:
        with open(path, "rb") as f:
            await self.call("sendDocument", timeout=300, files={"document": (filename, f)},
                            chat_id=str(chat_id), caption=caption[:1000], parse_mode="HTML")

    async def answer_callback(self, callback_id: str, text: str = "") -> None:
        try:
            await self.call("answerCallbackQuery", callback_query_id=callback_id, text=text[:190])
        except Exception:  # cosmetic only
            pass

    async def clear_buttons(self, chat_id: int, message_id: int) -> None:
        try:
            await self.call("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                            reply_markup={"inline_keyboard": []})
        except Exception:
            pass

    async def download_file(self, file_id: str) -> bytes:
        info = await self.call("getFile", file_id=file_id)
        resp = await self.http.get(f"{self.file_base}/{info['file_path']}")
        resp.raise_for_status()
        return resp.content

    async def get_updates(self, offset: int | None, timeout: int = 50) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"timeout": timeout, "allowed_updates": ALLOWED_UPDATES}
        if offset is not None:
            params["offset"] = offset
        return await self.call("getUpdates", timeout=timeout + 15, **params)
