"""Glue: turns Telegram updates into assistant turns, and fires reminders."""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
from collections import OrderedDict, defaultdict
from datetime import datetime, timezone
from typing import Any

from google.genai import errors as genai_errors
from google.genai import types

from .brain import Brain
from .claude_brain import ClaudeBrain, wake_word
from .rentals import format_results, today_local
from .config import Settings
from .storage import Storage
from .telegram import Telegram
from .tools import fmt_local, next_occurrence, user_tz
from .voice import Voice, VoiceUnavailable

log = logging.getLogger(__name__)

MAX_INLINE_FILE_BYTES = 20 * 1024 * 1024  # Telegram bots can download up to 20 MB
TEXT_MIME_PREFIXES = ("text/",)
TEXT_MIME_TYPES = {"application/json", "application/xml", "application/x-yaml", "application/csv"}
IMAGE_MIME_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}

HELP = """Hi! I'm {name}, your assistant. Just talk to me — type or send a voice note.

I can:
• answer questions and look things up on the web
• keep your to-do list
• set reminders ("remind me to call mum at 6pm")
• remember things about you
• read photos, PDFs and text files
• reply with voice
• hunt for apartments and send you new listings every day
• hand you over to 003, my partner: start a message with "003" to talk to 003, and say my name to come back

Commands:
/tasks — your to-do list
/reminders — upcoming reminders
/memory — what I remember about you
/voice always|auto|off — when I reply with voice
/rentals — apartments for rent right now (/rentals new, /rentals all)
/rentals on 8 — daily new-listing alert at 8:00 · /rentals off · /rentals max 950
/reset — start a fresh conversation (memories, tasks and reminders are kept)"""


class Bot:
    def __init__(self, settings: Settings, storage: Storage | None = None, telegram: Telegram | None = None,
                 brain: Brain | None = None, voice: Voice | None = None,
                 claude: ClaudeBrain | None = None):
        self.settings = settings
        self.storage = storage or Storage(settings.db_path)
        self.tg = telegram or Telegram(settings.telegram_token)
        self.brain = brain or Brain(settings, self.storage)
        self.voice = voice or Voice(settings.tts_voice)
        self.claude = claude or (ClaudeBrain(settings, self.storage, self.brain) if settings.anthropic_api_key else None)
        self.brain.partner = self.claude
        self._chat_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._seen_updates: OrderedDict[int, None] = OrderedDict()
        self._tasks: set[asyncio.Task] = set()

    # ---------- entry points ----------
    def submit(self, update: dict[str, Any]) -> None:
        """Handle an update in the background (so webhooks return immediately)."""
        uid = update.get("update_id")
        if uid is not None:
            if uid in self._seen_updates:
                return  # Telegram re-delivered it
            self._seen_updates[uid] = None
            while len(self._seen_updates) > 1000:
                self._seen_updates.popitem(last=False)
        task = asyncio.create_task(self._safe_handle(update))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _safe_handle(self, update: dict[str, Any]) -> None:
        try:
            await self.handle_update(update)
        except Exception:
            log.exception("Failed to handle update %s", update.get("update_id"))

    async def poll_forever(self) -> None:
        await self.tg.call("deleteWebhook")
        log.info("Polling Telegram for messages…")
        offset = None
        while True:
            try:
                updates = await self.tg.get_updates(offset)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("getUpdates failed: %s; retrying in 5s", e)
                await asyncio.sleep(5)
                continue
            for u in updates:
                offset = u["update_id"] + 1
                self.submit(u)

    # ---------- message handling ----------
    def allowed(self, user_id: int | None) -> bool:
        return not self.settings.allowed_user_ids or user_id in self.settings.allowed_user_ids

    async def handle_update(self, update: dict[str, Any]) -> None:
        msg = update.get("message")
        if not msg:
            return
        chat_id = msg["chat"]["id"]
        user = msg.get("from") or {}
        if not self.allowed(user.get("id")):
            await self.tg.send_text(
                chat_id,
                f"Sorry, this is a private assistant. (Your Telegram user id is <code>{user.get('id')}</code> — "
                "the owner can add it to ALLOWED_USER_IDS.)",
            )
            return

        text = (msg.get("text") or msg.get("caption") or "").strip()
        if text.startswith("/") and await self.handle_command(chat_id, text):
            return

        async with self._chat_locks[chat_id]:
            await self._converse(chat_id, msg, user, text)

    async def _converse(self, chat_id: int, msg: dict[str, Any], user: dict[str, Any], text: str) -> None:
        typing = asyncio.create_task(self._keep_typing(chat_id))
        try:
            via_voice = False
            attachments: list[types.Part] = []

            voice_obj = msg.get("voice") or msg.get("audio") or msg.get("video_note")
            if voice_obj:
                try:
                    audio = await self.tg.download_file(voice_obj["file_id"])
                    mime = voice_obj.get("mime_type") or ("video/mp4" if "video_note" in msg else "audio/ogg")
                    heard = await self.brain.transcribe(audio, mime)
                except Exception:
                    log.exception("Transcription failed")
                    await self.tg.send_text(chat_id, "Sorry, I couldn't listen to that voice message — "
                                                     "could you try again or type it?")
                    return
                if not heard:
                    await self.tg.send_text(chat_id, "Sorry, I couldn't make out anything in that voice message.")
                    return
                via_voice = True
                text = f"{text}\n{heard}".strip()

            attachments, note = await self._collect_attachments(msg)
            if note:
                text = f"{text}\n{note}".strip()
            if not text and not attachments:
                await self.tg.send_text(chat_id, "I can read text, voice notes, photos, PDFs and text files — "
                                                 "that type of message isn't something I can open yet.")
                return

            who, stripped = wake_word(text)
            if who:
                self.storage.set_setting(chat_id, "active_assistant", who)
                text = stripped
            active = self.storage.get_setting(chat_id, "active_assistant", "onntyme")
            if who and not text and not attachments:
                typing.cancel()
                if who == "003" and not self.claude:
                    self.storage.set_setting(chat_id, "active_assistant", "onntyme")
                    await self.tg.send_text(chat_id, "003 isn't switched on yet: the server needs an "
                                                     "ANTHROPIC_API_KEY. You're still talking to "
                                                     f"{html.escape(self.settings.assistant_name)}.")
                else:
                    name = "003" if who == "003" else self.settings.assistant_name
                    hello = f"{html.escape(name)} here. What do you need?"
                    await self.tg.send_text(chat_id, f"<b>003:</b> {hello}" if who == "003" else hello)
                    await self._maybe_speak(chat_id, hello, via_voice,
                                            self.settings.claude_tts_voice if who == "003" else None)
                return
            if active == "003" and self.claude and not attachments:
                reply = await self.claude.respond(chat_id, text, user_name=user.get("first_name"),
                                                  via_voice=via_voice)
                typing.cancel()
                await self.tg.send_text(chat_id, f"<b>003:</b> {reply}",
                                        reply_to=msg.get("message_id") if via_voice else None)
                await self._maybe_speak(chat_id, reply, via_voice, self.settings.claude_tts_voice)
                return
            if active == "003" and not self.claude:
                self.storage.set_setting(chat_id, "active_assistant", "onntyme")
                text = f"{text}\n(The user asked for 003, but 003 isn't set up: tell them it needs an ANTHROPIC_API_KEY.)"
            try:
                reply = await self.brain.respond(
                    chat_id, text, user_name=user.get("first_name"), attachments=attachments, via_voice=via_voice
                )
            except genai_errors.APIError as e:
                log.error("Gemini API error %s: %s", e.code, e)
                if e.code == 429:
                    reply = ("I've hit my free usage limit for now — give me a minute (or until tomorrow if "
                             "it's the daily limit) and try again.")
                elif e.code in (400, 401, 403) and "key" in str(e).lower():
                    reply = "I'm not set up correctly (my Gemini API key is missing or invalid)."
                else:
                    reply = "Something went wrong on my side. Please try again."
            except Exception:
                log.exception("Assistant turn failed")
                reply = "I couldn't reach my brain just now. Please try again."
        finally:
            typing.cancel()

        await self.tg.send_text(chat_id, reply, reply_to=msg.get("message_id") if via_voice else None)
        await self._maybe_speak(chat_id, reply, via_voice)

    async def _collect_attachments(self, msg: dict[str, Any]) -> tuple[list[types.Part], str]:
        blocks: list[types.Part] = []
        notes: list[str] = []
        if msg.get("photo"):
            photo = max(msg["photo"], key=lambda p: p.get("file_size", 0))
            data = await self.tg.download_file(photo["file_id"])
            blocks.append(types.Part.from_bytes(data=data, mime_type="image/jpeg"))
        doc = msg.get("document")
        if doc:
            mime = doc.get("mime_type") or ""
            name = doc.get("file_name") or "file"
            if doc.get("file_size", 0) > MAX_INLINE_FILE_BYTES:
                notes.append(f"(The user sent a file '{name}' that is too large for me to open.)")
            elif mime == "application/pdf":
                data = await self.tg.download_file(doc["file_id"])
                blocks.append(types.Part(text=f"(Attached PDF: {name})"))
                blocks.append(types.Part.from_bytes(data=data, mime_type="application/pdf"))
            elif mime in IMAGE_MIME_TYPES:
                data = await self.tg.download_file(doc["file_id"])
                blocks.append(types.Part.from_bytes(data=data, mime_type=mime))
            elif mime.startswith(TEXT_MIME_PREFIXES) or mime in TEXT_MIME_TYPES:
                data = await self.tg.download_file(doc["file_id"])
                body = data.decode("utf-8", errors="replace")
                blocks.append(types.Part(text=f"<file name=\"{name}\">\n{body}\n</file>"))
            else:
                notes.append(f"(The user sent a file '{name}' of type {mime or 'unknown'}, which I can't open.)")
        if msg.get("location"):
            loc = msg["location"]
            notes.append(f"(The user shared their location: {loc['latitude']}, {loc['longitude']}.)")
        return blocks, "\n".join(notes)

    async def _maybe_speak(self, chat_id: int, reply: str, via_voice: bool, voice: str | None = None) -> None:
        mode = self.storage.get_setting(chat_id, "voice", "auto")
        if mode == "off" or (mode == "auto" and not via_voice):
            return
        try:
            await self.tg.send_typing(chat_id, "record_voice")
            audio, filename, mime = await self.voice.synthesize(reply, voice)
            await self.tg.send_voice(chat_id, audio, filename, mime)
        except VoiceUnavailable as e:
            log.info("No voice reply: %s", e)
        except Exception:
            log.exception("Voice reply failed")

    async def _keep_typing(self, chat_id: int) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            while True:
                await self.tg.send_typing(chat_id)
                await asyncio.sleep(4.5)

    # ---------- slash commands ----------
    async def handle_command(self, chat_id: int, text: str) -> bool:
        cmd, _, arg = text.partition(" ")
        cmd = cmd.split("@")[0].lower()
        arg = arg.strip().lower()
        if cmd == "/rentals":
            await self.rentals_command(chat_id, arg)
            return True
        tz = user_tz(self.storage, chat_id, self.settings.default_timezone)

        if cmd in ("/start", "/help"):
            await self.tg.send_text(chat_id, html.escape(HELP.format(name=self.settings.assistant_name)))
        elif cmd == "/reset":
            async with self._chat_locks[chat_id]:
                self.storage.clear_history(chat_id)
            await self.tg.send_text(chat_id, "Fresh start! I still remember your saved memories, tasks and reminders.")
        elif cmd == "/tasks":
            tasks = self.storage.list_tasks(chat_id)
            lines = [f"#{t['id']} {html.escape(t['title'])}" + (f" <i>(due {html.escape(t['due'])})</i>" if t["due"] else "")
                     for t in tasks]
            await self.tg.send_text(chat_id, "<b>To-do</b>\n" + "\n".join(lines) if lines else "Your to-do list is empty.")
        elif cmd == "/reminders":
            rows = self.storage.list_reminders(chat_id)
            lines = [f"#{r['id']} {fmt_local(datetime.fromisoformat(r['fire_at']), tz)} — {html.escape(r['text'])}"
                     + ("" if r["repeat"] == "none" else f" <i>({r['repeat']})</i>") for r in rows]
            await self.tg.send_text(chat_id, "<b>Reminders</b>\n" + "\n".join(lines) if lines else "No upcoming reminders.")
        elif cmd == "/memory":
            mems = self.storage.list_memories(chat_id)
            lines = [f"#{m['id']} {html.escape(m['fact'])}" for m in mems]
            await self.tg.send_text(chat_id, "<b>What I remember</b>\n" + "\n".join(lines) if lines
                                    else "I haven't saved anything about you yet.")
        elif cmd == "/voice":
            if arg not in ("always", "auto", "off"):
                current = self.storage.get_setting(chat_id, "voice", "auto")
                await self.tg.send_text(chat_id, f"Voice replies are <b>{current}</b>. Use /voice always, /voice auto "
                                                 "(only when you send voice) or /voice off.")
            else:
                self.storage.set_setting(chat_id, "voice", arg)
                await self.tg.send_text(chat_id, f"Voice replies: <b>{arg}</b>.")
        else:
            return False  # unknown command: let the assistant handle it as text
        return True

    # ---------- reminders ----------
    async def reminder_loop(self, interval: float = 15.0) -> None:
        while True:
            try:
                await self.fire_due_reminders()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Reminder loop error")
            await asyncio.sleep(interval)

    async def fire_due_reminders(self) -> int:
        now = datetime.now(timezone.utc)
        due = self.storage.due_reminders(now)
        for r in due:
            chat_id = r["chat_id"]
            tz = user_tz(self.storage, chat_id, self.settings.default_timezone)
            try:
                await self.tg.send_text(chat_id, f"⏰ <b>Reminder:</b> {html.escape(r['text'])}")
            except Exception:
                log.exception("Could not deliver reminder %s", r["id"])
                continue
            fire_at = datetime.fromisoformat(r["fire_at"])
            self.storage.reschedule_reminder(r["id"], next_occurrence(fire_at, r["repeat"], tz, now))
            self.storage.add_event(chat_id, f"you sent reminder #{r['id']} at {fmt_local(now, tz)}: {r['text']!r}")
            if self.storage.get_setting(chat_id, "voice", "auto") == "always":
                await self._maybe_speak(chat_id, f"Reminder: {r['text']}", True)
        return len(due)

    # ---------- rentals ----------
    async def rentals_command(self, chat_id: int, arg: str) -> None:
        words = arg.split()
        tz = user_tz(self.storage, chat_id, self.settings.default_timezone)
        if words[:1] == ["off"]:
            self.storage.set_setting(chat_id, "rentals_alert", "off")
            await self.tg.send_text(chat_id, "Daily rental alerts are off. /rentals on turns them back on.")
            return
        if words[:1] == ["max"]:
            try:
                price = int(words[1].replace("$", "").replace(",", ""))
                assert 200 <= price <= 20000
            except (IndexError, ValueError, AssertionError):
                await self.tg.send_text(chat_id, "Use it like <code>/rentals max 950</code>.")
                return
            self.storage.set_setting(chat_id, "rentals_max_price", str(price))
            await self.tg.send_text(chat_id, f"Max rent set to <b>${price:,}</b>. I'll also show close calls up to "
                                             f"${price + 100:,}, and 2-bedrooms up to ${price + 50:,}.")
            return
        if words[:1] == ["on"]:
            hour = self.settings.rental_alert_hour
            if len(words) > 1:
                try:
                    hour = int(words[1].split(":")[0])
                    assert 0 <= hour <= 23
                except (ValueError, AssertionError):
                    await self.tg.send_text(chat_id, "Use it like <code>/rentals on 8</code> (hour 0-23).")
                    return
            self.storage.set_setting(chat_id, "rentals_alert", "on")
            self.storage.set_setting(chat_id, "rentals_hour", str(hour))
            self.storage.set_setting(chat_id, "rentals_last_alert", today_local(tz))
            await self.tg.send_text(chat_id, f"Daily rental alerts are on: every day at <b>{hour:02d}:00</b> "
                                             f"({tz.key}) I'll send listings I haven't shown you yet. "
                                             "Here's what's up right now:")
            await self.send_rentals(chat_id, only_new=False)
            return
        if words[:1] == ["status"]:
            on = chat_id in self.rental_alert_chats()
            hour = self.storage.get_setting(chat_id, "rentals_hour", str(self.settings.rental_alert_hour))
            p = self.brain.rentals.prefs(chat_id)
            fb = "on" if self.settings.scrapecreators_api_key else "off (no SCRAPECREATORS_API_KEY)"
            await self.tg.send_text(chat_id, f"Daily alerts: <b>{'on at ' + hour + ':00' if on else 'off'}</b>\n"
                                             f"Max rent: ${p.max_price:,} (close calls to ${p.stretch_price:,})\n"
                                             f"Area: {self.settings.rentals_postal}, "
                                             f"{self.settings.rentals_radius_miles:g} miles\n"
                                             f"Craigslist: on · Facebook Marketplace: {fb}")
            return
        await self.send_rentals(chat_id, only_new=words[:1] == ["new"], limit=40 if words[:1] == ["all"] else 10)

    async def send_rentals(self, chat_id: int, *, only_new: bool, limit: int = 10, alert: bool = False) -> int:
        """Search, send the results, and remember them as seen. Returns how many listings were sent."""
        if not alert:
            await self.tg.send_typing(chat_id)
        matches, notes = await self.brain.rentals.search(chat_id)
        seen = self.storage.seen_rentals(chat_id)
        new = [l for l in matches if l.id not in seen]
        shown = new if only_new else matches
        self.storage.mark_rentals_seen(chat_id, [l.id for l in matches])
        if alert and not new:
            return 0
        if alert:
            heading = f"🏠 {len(new)} new rental listing{'s' if len(new) != 1 else ''} today"
        elif only_new:
            heading = f"{len(new)} listing{'s' if len(new) != 1 else ''} you haven't seen"
        else:
            heading = f"{len(matches)} rentals matching your budget ({len(new)} new)"
        await self.tg.send_text(chat_id, format_results(shown, heading, limit, notes))
        return len(shown[:limit])

    def rental_alert_chats(self) -> set[int]:
        on = set(self.storage.chats_with_setting("rentals_alert", "on")) | self.settings.rental_alert_chat_ids
        return on - set(self.storage.chats_with_setting("rentals_alert", "off"))

    async def rental_alert_loop(self, interval: float = 300.0) -> None:
        while True:
            try:
                await self.send_due_rental_alerts()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Rental alert loop error")
            await asyncio.sleep(interval)

    async def send_due_rental_alerts(self) -> int:
        sent = 0
        for chat_id in self.rental_alert_chats():
            tz = user_tz(self.storage, chat_id, self.settings.default_timezone)
            hour = int(self.storage.get_setting(chat_id, "rentals_hour", str(self.settings.rental_alert_hour)))
            today = today_local(tz)
            if datetime.now(tz).hour < hour or self.storage.get_setting(chat_id, "rentals_last_alert") == today:
                continue
            self.storage.set_setting(chat_id, "rentals_last_alert", today)  # once a day, even if it fails
            try:
                sent += await self.send_rentals(chat_id, only_new=True, alert=True)
            except Exception:
                log.exception("Rental alert for chat %s failed", chat_id)
        return sent

    async def close(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        await self.brain.rentals.close()
        await self.tg.close()
