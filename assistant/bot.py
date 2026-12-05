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
from .forms import DOCX_MIME, FormError, is_sensitive, mask
from .tools import fmt_local, next_occurrence, user_tz
from .voice import Voice, VoiceUnavailable

TELEGRAM_VIDEO_LIMIT = 50 * 1024 * 1024  # bots can upload up to 50 MB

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
• fill out forms: send me a PDF, Word file or photo of a form, or ask me to find one
• hunt for apartments and send you new listings every day
• hand you over to 003, my partner: start a message with "003" to talk to 003, and say my name to come back

Commands:
/tasks — your to-do list
/reminders — upcoming reminders
/memory — what I remember about you
/voice always|auto|off — when I reply with voice
/forms — forms you've sent me and filled copies
/profile — the details I use to fill forms
/approve · /cancel — approve or cancel the form fill I proposed
/rentals — apartments for rent right now (/rentals new, /rentals all)
/rentals on 8 — daily new-listing alert at 8:00 · /rentals off · /rentals max 950
/direct <idea> — write a video script; /go makes it
/quality draft|standard|cinematic — video look (and cost)
/engine onntyme|supercool — who makes the video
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
        self._pending_videos: dict[int, Any] = {}  # chat_id -> Production waiting for /go
        self._supercool_questions: set[int] = set()  # chats where SuperCool is waiting for /answer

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
        if update.get("callback_query"):
            await self.handle_button(update["callback_query"])
            return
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
                await self._send_outbox(chat_id)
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
        await self._send_outbox(chat_id)
        await self._maybe_speak(chat_id, reply, via_voice)

    # ---------- forms: approval ----------
    async def _send_outbox(self, chat_id: int) -> None:
        """Show fill plans the assistant prepared, each with Approve / Cancel buttons."""
        items = self.brain.forms.outbox.pop(chat_id, [])
        for item in items:
            fill = self.storage.get_fill(chat_id, item.fill_id)
            if not fill or fill["status"] != "pending":
                continue  # replaced by a later proposal in the same turn
            await self.tg.send_text(chat_id, item.text, buttons=[[("✅ Approve", f"fill:ok:{item.fill_id}"),
                                                                  ("✖️ Cancel", f"fill:no:{item.fill_id}")]])

    async def handle_button(self, cq: dict[str, Any]) -> None:
        user = cq.get("from") or {}
        msg = cq.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id") or user.get("id")
        if not self.allowed(user.get("id")) or chat_id is None:
            await self.tg.answer_callback(cq["id"], "Not allowed.")
            return
        parts = (cq.get("data") or "").split(":")
        if len(parts) != 3 or parts[0] != "fill" or not parts[2].isdigit():
            await self.tg.answer_callback(cq["id"])
            return
        if msg.get("message_id"):
            await self.tg.clear_buttons(chat_id, msg["message_id"])
        if parts[1] == "ok":
            await self.tg.answer_callback(cq["id"], "Filling it in…")
            await self.approve_fill(chat_id, int(parts[2]))
        else:
            await self.tg.answer_callback(cq["id"], "Cancelled.")
            await self.cancel_fill(chat_id, int(parts[2]))

    async def approve_fill(self, chat_id: int, fill_id: int | None = None) -> None:
        if fill_id is None:
            pending = self.storage.latest_pending_fill(chat_id)
            if not pending:
                await self.tg.send_text(chat_id, "There's no form waiting for your approval.")
                return
            fill_id = pending["id"]
        async with self._chat_locks[chat_id]:
            try:
                path, info = await asyncio.to_thread(self.brain.forms.execute, chat_id, fill_id)
            except FormError as e:
                await self.tg.send_text(chat_id, html.escape(str(e)))
                return
            except Exception as e:
                log.exception("Fill %s failed", fill_id)
                await self.tg.send_text(chat_id, f"Sorry, filling the form failed: {html.escape(str(e))[:400]}")
                self.storage.add_event(chat_id, f"filling fill #{fill_id} failed with an error: {e}")
                return
            try:
                await self.tg.send_document(chat_id, str(path), info["name"],
                                            caption=f"Filled (document #{info['document_id']}). Check it before "
                                                    "you sign and send it.")
            except Exception as e:
                log.exception("Could not send filled form")
                await self.tg.send_text(chat_id, f"Filled, but I couldn't send the file: {html.escape(str(e))[:300]}")
            self.storage.add_event(chat_id, f"the user approved fill #{fill_id}; the filled file "
                                            f"{info['name']!r} was sent to them as document #{info['document_id']}")

    async def cancel_fill(self, chat_id: int, fill_id: int | None = None) -> None:
        fill = (self.storage.get_fill(chat_id, fill_id) if fill_id is not None
                else self.storage.latest_pending_fill(chat_id))
        if not fill or fill["status"] != "pending":
            await self.tg.send_text(chat_id, "There's no form waiting for your approval.")
            return
        self.storage.set_fill_status(fill["id"], "cancelled")
        self.storage.add_event(chat_id, f"the user cancelled fill #{fill['id']} without filling it")
        await self.tg.send_text(chat_id, "Cancelled, nothing was written. Tell me what to change and I'll redo it.")

    def _keep_form(self, chat_id: int, name: str, mime: str, data: bytes) -> str:
        """Save a file the user sent so it can be filled later. Returns a note for the assistant."""
        try:
            d = self.brain.forms.save_upload(chat_id, name, mime, data)
        except Exception as e:
            log.warning("Could not keep %s as a form: %s", name, e)
            return ""
        return (f"(Saved as document #{d['id']} \"{d['name']}\". If it's a form to fill, use inspect_form "
                f"with document_id {d['id']}.)")

    async def _collect_attachments(self, msg: dict[str, Any]) -> tuple[list[types.Part], str]:
        blocks: list[types.Part] = []
        notes: list[str] = []
        chat_id = msg["chat"]["id"]
        if msg.get("photo"):
            photo = max(msg["photo"], key=lambda p: p.get("file_size", 0))
            data = await self.tg.download_file(photo["file_id"])
            blocks.append(types.Part.from_bytes(data=data, mime_type="image/jpeg"))
            notes.append(self._keep_form(chat_id, "photo.jpg", "image/jpeg", data))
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
                notes.append(self._keep_form(chat_id, name, mime, data))
            elif mime == DOCX_MIME or name.lower().endswith(".docx"):
                data = await self.tg.download_file(doc["file_id"])
                note = self._keep_form(chat_id, name, DOCX_MIME, data)
                blocks.append(types.Part(text=f"(Attached Word document: {name}. Use inspect_form to read it.)"))
                notes.append(note)
            elif mime in IMAGE_MIME_TYPES:
                data = await self.tg.download_file(doc["file_id"])
                blocks.append(types.Part.from_bytes(data=data, mime_type=mime))
                notes.append(self._keep_form(chat_id, name, mime, data))
            elif mime.startswith(TEXT_MIME_PREFIXES) or mime in TEXT_MIME_TYPES:
                data = await self.tg.download_file(doc["file_id"])
                body = data.decode("utf-8", errors="replace")
                blocks.append(types.Part(text=f"<file name=\"{name}\">\n{body}\n</file>"))
            else:
                notes.append(f"(The user sent a file '{name}' of type {mime or 'unknown'}, which I can't open.)")
        if msg.get("location"):
            loc = msg["location"]
            notes.append(f"(The user shared their location: {loc['latitude']}, {loc['longitude']}.)")
        return blocks, "\n".join(n for n in notes if n)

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
        raw_arg = arg.strip()
        arg = raw_arg.lower()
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
        elif cmd == "/approve":
            self._spawn(self.approve_fill(chat_id, int(arg.lstrip("#")) if arg.lstrip("#").isdigit() else None))
        elif cmd == "/cancel":
            await self.cancel_fill(chat_id, int(arg.lstrip("#")) if arg.lstrip("#").isdigit() else None)
        elif cmd == "/forms":
            docs = self.storage.list_documents(chat_id)
            lines = [f"#{d['id']} {html.escape(d['name'])}" for d in docs]
            await self.tg.send_text(chat_id, "<b>Your forms and documents</b>\n" + "\n".join(lines) if lines else
                                    "No forms yet. Send me a PDF, Word file or photo of a form, or ask me to find one.")
        elif cmd == "/profile":
            if arg.startswith("forget "):
                field = arg[7:].strip().replace(" ", "_")
                done = self.storage.delete_profile(chat_id, field)
                await self.tg.send_text(chat_id, "Removed." if done else f"No detail called {html.escape(field)}.")
                return True
            prof = self.storage.get_profile(chat_id)
            lines = [f"{html.escape(k.replace('_', ' '))}: {html.escape(mask(v) if is_sensitive(k) else v)}"
                     for k, v in prof.items()]
            await self.tg.send_text(chat_id, ("<b>Your details for forms</b>\n" + "\n".join(lines) +
                                              "\n\n<i>Tell me anything to add or change. /profile forget "
                                              "&lt;field&gt; removes one.</i>") if lines else
                                    "I don't have any details for forms yet. Just tell me (name, address, date "
                                    "of birth, …) or I'll ask as forms need them.")
        elif cmd == "/direct":
            if not raw_arg:
                await self.tg.send_text(chat_id, "Tell me the video: <code>/direct a 30-second trailer about a "
                                                 "street racer chasing one last win</code>")
            else:
                self._spawn(self.plan_video(chat_id, raw_arg))
        elif cmd == "/go":
            if chat_id not in self._pending_videos:
                await self.tg.send_text(chat_id, "No script waiting. Start with /direct &lt;your idea&gt;.")
            else:
                self._spawn(self.render_video(chat_id, self._pending_videos.pop(chat_id)))
        elif cmd == "/engine":
            from onntyme_media.config import ENGINES
            if arg not in ENGINES:
                await self.tg.send_text(chat_id, f"Videos are made by <b>{self._media_settings(chat_id).engine}</b>.\n"
                                                 "onntyme — our pipeline, you pay fal.ai per scene (/quality sets the look)\n"
                                                 "supercool — SuperCool's agent makes it from your script, "
                                                 "using your SuperCool credits")
            else:
                self.storage.set_setting(chat_id, "media_engine", arg)
                await self.tg.send_text(chat_id, f"Video engine: <b>{arg}</b>.")
        elif cmd == "/answer":
            if chat_id not in self._supercool_questions or not raw_arg:
                await self.tg.send_text(chat_id, "SuperCool isn't waiting on an answer right now.")
            else:
                self._supercool_questions.discard(chat_id)
                self._spawn(self._supercool_job(chat_id, raw_arg, "SuperCool", None))
        elif cmd == "/quality":
            from onntyme_media.config import QUALITIES
            if arg not in QUALITIES:
                await self.tg.send_text(chat_id, f"Video quality is <b>{self._media_settings(chat_id).quality}</b>.\n"
                                                 "draft — free title cards, for checking the story\n"
                                                 "standard — AI pictures with slow camera moves (cents)\n"
                                                 "cinematic — AI video clips per scene (dollars)")
            else:
                self.storage.set_setting(chat_id, "media_quality", arg)
                await self.tg.send_text(chat_id, f"Video quality: <b>{arg}</b>.")
        else:
            return False  # unknown command: let the assistant handle it as text
        return True

    # ---------- OnnTyme Media ----------
    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _media_settings(self, chat_id: int):
        from dataclasses import replace
        from onntyme_media.config import MediaSettings
        base = MediaSettings()
        return replace(base, quality=self.storage.get_setting(chat_id, "media_quality", base.quality),
                       engine=self.storage.get_setting(chat_id, "media_engine", base.engine))

    async def plan_video(self, chat_id: int, brief: str) -> None:
        """Step 1, like Director Mode: write the script and show it with a cost estimate."""
        from onntyme_media import plan_video
        from onntyme_media.visuals import estimate_cost

        ms = self._media_settings(chat_id)
        await self.tg.send_text(chat_id, "🎬 Writing the script…")
        try:
            prod = await plan_video(brief, ms)
        except Exception as e:
            log.exception("Script failed")
            await self.tg.send_text(chat_id, f"Sorry, I couldn't write the script: {html.escape(str(e))[:500]}")
            return
        self._pending_videos[chat_id] = prod
        await self.tg.send_text(chat_id, f"<pre>{html.escape(prod.script())}</pre>")
        if ms.engine == "supercool":
            from onntyme_media.supercool import SuperCool
            try:
                sc = SuperCool(ms.supercool_api_key)
                try:
                    bal = f"You have {await sc.credits():g} SuperCool credits."
                finally:
                    await sc.close()
            except Exception as e:
                bal = f"(Couldn't check your SuperCool balance: {html.escape(str(e))[:200]})"
            await self.tg.send_text(chat_id, f"Engine <b>SuperCool</b>. {bal}\n"
                                             "Send /go to have SuperCool make it, /direct again to rewrite, "
                                             "or /engine onntyme to use our pipeline.")
            return
        cost = estimate_cost(prod, ms)
        price = "free" if cost == 0 else f"about ${cost:.2f} in AI generation"
        await self.tg.send_text(chat_id, f"Quality <b>{ms.quality}</b>, {price}.\n"
                                         "Send /go to make it, /direct again to rewrite, or /quality to change the look.")

    async def render_video(self, chat_id: int, prod) -> None:
        """Step 2: scenes, voiceover and edit, then send the video."""
        from onntyme_media import render_video

        ms = self._media_settings(chat_id)
        if ms.engine == "supercool":
            from onntyme_media.supercool import brief_from_production
            await self._supercool_job(chat_id, brief_from_production(prod, ms.aspect), prod.title, prod)
            return

        async def progress(_: str) -> None:
            await self.tg.send_typing(chat_id, "upload_video")

        await self.tg.send_text(chat_id, "Making it now. This takes a few minutes.")
        try:
            result = await render_video(prod, self._media_settings(chat_id), progress=progress)
        except Exception as e:
            log.exception("Video failed")
            await self.tg.send_text(chat_id, f"Sorry, the video failed: {html.escape(str(e))[:500]}")
            return
        if result.video.stat().st_size > TELEGRAM_VIDEO_LIMIT:
            await self.tg.send_text(chat_id, f"Done, but it's over Telegram's 50 MB limit. Saved at "
                                             f"<code>{html.escape(str(result.video))}</code>.")
            return
        await self.tg.send_video(chat_id, str(result.video), caption=result.production.title)

    async def _supercool_job(self, chat_id: int, message: str, title: str, prod) -> None:
        """Send a message to SuperCool, relay its progress or question, and deliver the video."""
        from onntyme_media.pipeline import project_dir
        from onntyme_media.supercool import NeedsInput, SuperCool

        ms = self._media_settings(chat_id)

        async def progress(state: str) -> None:
            await self.tg.send_text(chat_id, f"SuperCool: {html.escape(state)}")

        await self.tg.send_text(chat_id, "Sent to SuperCool. Videos usually take several minutes; I'll send it here.")
        work = project_dir(ms, title)
        if prod is not None:
            prod.save(work / "production.json")
        try:
            sc = SuperCool(ms.supercool_api_key)
            try:
                res = await sc.run(message, work, progress)
            finally:
                await sc.close()
        except NeedsInput as q:
            self._supercool_questions.add(chat_id)
            await self.tg.send_text(chat_id, f"SuperCool asks: <i>{html.escape(q.question)}</i>\n"
                                             "Reply with /answer &lt;your answer&gt;.")
            return
        except Exception as e:
            log.exception("SuperCool failed")
            await self.tg.send_text(chat_id, f"Sorry, SuperCool didn't finish: {html.escape(str(e))[:500]}")
            return
        for path in res.videos or res.files:
            if path.stat().st_size > TELEGRAM_VIDEO_LIMIT:
                await self.tg.send_text(chat_id, f"{html.escape(path.name)} is over Telegram's 50 MB limit. "
                                                 f"Saved at <code>{html.escape(str(path))}</code>.")
            elif path in res.videos:
                await self.tg.send_video(chat_id, str(path), caption=title)
        links = " ".join(f'<a href="{html.escape(u)}">open in SuperCool</a>' for u in res.links[:1])
        await self.tg.send_text(chat_id, f"Done. SuperCool credits used: <b>{res.credits_used:g}</b>. {links}")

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
        await self.brain.forms.close()
        await self.tg.close()
