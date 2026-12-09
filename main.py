"""Telegram assistant server.

Run locally (no public URL needed):   python main.py            (MODE=polling, the default)
Run behind a public HTTPS URL:        MODE=webhook WEBHOOK_URL=https://... uvicorn main:app
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

from assistant.bot import Bot
from assistant.config import settings
from assistant.voice import Voice

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("main")

bot: Bot | None = None
webhook_secret = settings.webhook_secret or secrets.token_urlsafe(32)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global bot
    if not settings.telegram_token:
        raise RuntimeError("Set TELEGRAM_BOT_TOKEN (from @BotFather) in the environment or .env file.")
    if not settings.gemini_api_key:
        raise RuntimeError("Set GEMINI_API_KEY (free from https://aistudio.google.com/apikey).")
    if not settings.allowed_user_ids:
        log.warning("ALLOWED_USER_IDS is empty: ANYONE who finds this bot can use it (and your free quota).")

    bot = Bot(settings)
    background = [asyncio.create_task(bot.reminder_loop()), asyncio.create_task(bot.rental_alert_loop())]

    if settings.keep_awake and settings.webhook_url:
        background.append(asyncio.create_task(keep_awake(bot, settings.webhook_url)))

    if settings.mode == "webhook" and not settings.webhook_url:
        raise RuntimeError("MODE=webhook needs WEBHOOK_URL (your server's public https:// address).")
    try:
        if settings.mode == "webhook":
            await bot.tg.call("setWebhook", url=f"{settings.webhook_url}/webhook", secret_token=webhook_secret,
                              allowed_updates=["message"], drop_pending_updates=False)
            log.info("Webhook registered at %s/webhook", settings.webhook_url)
        me = await bot.tg.call("getMe")
        log.info("%s is running as @%s (%s mode)", settings.assistant_name, me.get("username"), settings.mode)
    except Exception as e:
        # A bad or revoked TELEGRAM_BOT_TOKEN shouldn't take down the rest (the 003 phone app, reminders).
        log.error("Telegram isn't working: %s. Check TELEGRAM_BOT_TOKEN (BotFather -> /mybots -> API Token). "
                  "The phone app still works.", e)
    if settings.mode != "webhook":
        background.append(asyncio.create_task(bot.poll_forever()))
    try:
        yield
    finally:
        for task in background:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await bot.close()


async def keep_awake(bot: Bot, url: str) -> None:
    """Ping our own public URL so free hosting doesn't put the bot to sleep (reminders need it awake)."""
    while True:
        await asyncio.sleep(600)
        try:
            await bot.tg.http.get(f"{url}/health", timeout=30)
        except Exception as e:
            log.info("keep-awake ping failed: %s", e)


app = FastAPI(lifespan=lifespan)


@app.get("/")
@app.get("/health")
def root():
    return {"status": "ok", "mode": settings.mode}


@app.post("/webhook")
async def telegram_webhook(req: Request, x_telegram_bot_api_secret_token: str | None = Header(default=None)):
    if not secrets.compare_digest(x_telegram_bot_api_secret_token or "", webhook_secret):
        raise HTTPException(status_code=403, detail="bad secret")
    update = await req.json()
    assert bot is not None
    bot.submit(update)  # process in the background; Telegram wants a fast 200
    return {"ok": True}


class PhoneRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    device: str = Field(default="phone", max_length=40)


@app.post("/api/003")
async def phone_003(body: PhoneRequest, authorization: str | None = Header(default=None)):
    """The 003 phone app (Android) or iPhone Shortcut sends what you said here and speaks the answer."""
    if not settings.phone_api_key:
        raise HTTPException(status_code=503, detail="Set PHONE_API_KEY on the server to use the phone app.")
    token = (authorization or "").removeprefix("Bearer ").strip()
    if not secrets.compare_digest(token.encode(), settings.phone_api_key.encode()):
        raise HTTPException(status_code=401, detail="wrong key")
    assert bot is not None
    reply = await bot.phone_turn(body.text, body.device)
    return {"reply": Voice.speakable(reply), "reply_html": reply}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
