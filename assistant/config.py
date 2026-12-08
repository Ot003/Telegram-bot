"""Configuration, read from environment variables (or a local .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader so the bot runs without extra dependencies."""
    if not path.is_file():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


_load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def _int_set(value: str) -> set[int]:
    return {int(v) for v in value.replace(" ", "").split(",") if v}


@dataclass(frozen=True)
class Settings:
    telegram_token: str = field(default_factory=lambda: os.environ.get("TELEGRAM_BOT_TOKEN", ""))
    # Public HTTPS base URL of this server, e.g. https://my-bot.onrender.com
    # When set (and MODE=webhook), the bot registers <WEBHOOK_URL>/webhook with Telegram.
    # On Render, RENDER_EXTERNAL_URL is set automatically, so nothing needs typing.
    webhook_url: str = field(default_factory=lambda: (
        os.environ.get("WEBHOOK_URL") or os.environ.get("RENDER_EXTERNAL_URL", "")).rstrip("/"))
    webhook_secret: str = field(default_factory=lambda: os.environ.get("WEBHOOK_SECRET", ""))
    # "webhook" (Telegram pushes updates to /webhook) or "polling" (bot pulls updates; no public URL needed)
    mode: str = field(default_factory=lambda: os.environ.get(
        "MODE", "webhook" if os.environ.get("RENDER_EXTERNAL_URL") else "polling").lower())
    # Free hosts (e.g. Render) put the app to sleep after ~15 idle minutes, which would stop
    # reminders. When set, the app pings its own public URL every 10 minutes to stay awake.
    keep_awake: bool = field(default_factory=lambda: os.environ.get(
        "KEEP_AWAKE", "1" if os.environ.get("RENDER_EXTERNAL_URL") else "0") == "1")
    allowed_user_ids: set[int] = field(
        default_factory=lambda: _int_set(os.environ.get("ALLOWED_USER_IDS", ""))
    )
    # Free key from https://aistudio.google.com/apikey (no credit card needed)
    gemini_api_key: str = field(
        default_factory=lambda: os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY", "")
    )
    # "-latest" alias always points at Google's current Flash-Lite model, which has the
    # most generous free daily quota. Use gemini-flash-latest for a smarter, lower-quota model.
    model: str = field(default_factory=lambda: os.environ.get("GEMINI_MODEL", "gemini-flash-lite-latest"))
    assistant_name: str = field(default_factory=lambda: os.environ.get("ASSISTANT_NAME", "Ava"))
    default_timezone: str = field(default_factory=lambda: os.environ.get("DEFAULT_TIMEZONE", "UTC"))
    db_path: str = field(default_factory=lambda: os.environ.get("DB_PATH", "assistant.db"))
    # Free Microsoft neural voices (edge-tts). The "Multilingual" ones are the most natural-sounding.
    tts_voice: str = field(default_factory=lambda: os.environ.get("TTS_VOICE", "en-US-AvaMultilingualNeural"))
    # 003: a second assistant on Claude. Say "003, ..." in the chat. Needs an Anthropic API key
    # (console.anthropic.com, pay as you go). Without one, 003 is simply off.
    anthropic_api_key: str = field(default_factory=lambda: os.environ.get("ANTHROPIC_API_KEY", ""))
    claude_model: str = field(default_factory=lambda: os.environ.get("CLAUDE_MODEL", "claude-opus-5-5"))
    claude_tts_voice: str = field(default_factory=lambda: os.environ.get("CLAUDE_TTS_VOICE",
                                                                         "en-US-AndrewMultilingualNeural"))
    # ---- 003 phone app (Android app / iPhone Shortcut) ----
    # The phone sends what you said to POST /api/003 with this key. Pick any long random string and type
    # the same one into the app. Without it, the phone endpoint is off.
    phone_api_key: str = field(default_factory=lambda: os.environ.get("PHONE_API_KEY", ""))
    # Whose memories, tasks and reminders the phone uses: your Telegram user id. Defaults to the first
    # id in ALLOWED_USER_IDS, so phone and Telegram share everything.
    phone_chat_id: int = field(default_factory=lambda: int(os.environ.get("PHONE_CHAT_ID") or 0))
    # 1 = also post each phone conversation into your Telegram chat, so you have a record.
    phone_mirror: bool = field(default_factory=lambda: os.environ.get("PHONE_MIRROR_TO_TELEGRAM", "1") == "1")
    # How many recent messages Gemini sees each turn (older ones stay in the database).
    context_messages: int = field(default_factory=lambda: int(os.environ.get("CONTEXT_MESSAGES", "40")))
    # Start a fresh conversation after this many stored messages (long-term memories survive).
    max_history_messages: int = field(
        default_factory=lambda: int(os.environ.get("MAX_HISTORY_MESSAGES", "400"))
    )

    # ---- rental search (/rentals) ----
    # Facebook Marketplace via ScrapeCreators (https://scrapecreators.com). Optional: without it,
    # only Craigslist is searched. Each Marketplace query costs 1 ScrapeCreators credit.
    scrapecreators_api_key: str = field(default_factory=lambda: os.environ.get("SCRAPECREATORS_API_KEY", ""))
    # Craigslist city subdomain, e.g. greenbay for greenbay.craigslist.org
    craigslist_site: str = field(default_factory=lambda: os.environ.get("RENTALS_CRAIGSLIST_SITE", "greenbay"))
    # Centre of the search: ZIP for Craigslist, coordinates for Marketplace (default: Humboldt Rd /
    # Mount Mary Dr, east Green Bay).
    rentals_postal: str = field(default_factory=lambda: os.environ.get("RENTALS_POSTAL", "54311"))
    rentals_lat: float = field(default_factory=lambda: float(os.environ.get("RENTALS_LAT", "44.5225")))
    rentals_lng: float = field(default_factory=lambda: float(os.environ.get("RENTALS_LNG", "-87.955")))
    rentals_radius_miles: float = field(default_factory=lambda: float(os.environ.get("RENTALS_RADIUS_MILES", "8")))
    rentals_max_price: int = field(default_factory=lambda: int(os.environ.get("RENTALS_MAX_PRICE", "1000")))
    # Words that mark a listing as being in the preferred neighbourhood (ranked higher).
    rentals_area_words: list[str] = field(default_factory=lambda: [w.strip().lower() for w in os.environ.get(
        "RENTALS_AREA_WORDS",
        "humboldt,mount mary,mt mary,st ann,st. ann,saint ann,st anne,st. anne,saint anne,st anthony,"
        "st. anthony,baird creek,bellevue,east side,eastside,54311,nicolet,uwgb,finger rd,laverne,mossy oak",
    ).split(",") if w.strip()])
    rentals_fb_queries: list[str] = field(default_factory=lambda: [q.strip() for q in os.environ.get(
        "RENTALS_FB_QUERIES", "apartment for rent,1 bedroom for rent,lower duplex for rent").split(",") if q.strip()])
    # Daily alerts: these chats get new listings every day at RENTAL_ALERT_HOUR (their local time),
    # unless they send /rentals off. Usually your own Telegram user id. Survives restarts, unlike
    # turning alerts on with /rentals on (which is stored in the database).
    rental_alert_chat_ids: set[int] = field(
        default_factory=lambda: _int_set(os.environ.get("RENTAL_ALERT_CHAT_IDS", ""))
    )
    rental_alert_hour: int = field(default_factory=lambda: int(os.environ.get("RENTAL_ALERT_HOUR", "8")))


settings = Settings()
