# Telegram Assistant

A personal assistant you talk to on Telegram. You can type to it or send voice notes, and it answers in text and, if you want, out loud. It runs on Google Gemini's free tier, so it costs nothing to run.

## What it can do

- **Talk.** It keeps the thread of each conversation and replies like a person would.
- **Do tasks.** It keeps your to-do list, sets one-off or repeating reminders ("remind me every weekday at 9 to stretch"), and remembers facts about you between conversations.
- **Look things up.** It can search the web and read web pages for current information.
- **Read what you send.** Photos, PDFs and text files.
- **Voice.** It transcribes your voice notes and replies with a voice message. By default it replies in voice only when you spoke to it. Change this with `/voice always|auto|off` or just ask it to.

- **Make videos.** `/direct <idea>` writes a script, draws each scene, adds a voiceover and edits it all into one video with transitions. See [OnnTyme Media](onntyme_media/README.md).

- **Fill out forms.** Send a PDF, Word file or photo of a form, or ask it to find one ("get me a blank W-9"). It reads the form, fills it with your saved details, looks up public information it needs on the web, and asks you for anything it doesn't know. Before anything is written you see every value with **Approve** and **Cancel** buttons, and then it sends the filled file back. See [Forms](#forms).

- **Apartment hunting.** `/rentals` searches Craigslist (and Facebook Marketplace, with a ScrapeCreators key) for studios and 1-bedrooms under your max rent, lower units and private owners first, with close calls marked *option B*. It can also send you new listings every morning.

- **Two assistants, one chat.** Start a message with "003" (or say "double-oh-three" in a voice note) to talk to 003, a second assistant running on Claude. Say the bot's name, for example "OnnTyme, …", to switch back. Whoever you talked to last keeps answering until you say the other name. Both share memories, the to-do list, reminders and rental alerts, and each is told what the other just discussed. OnnTyme can also ask 003 for help with hard questions on its own. 003 needs `ANTHROPIC_API_KEY`, and each assistant replies in its own voice.

Commands: `/forms`, `/profile`, `/approve`, `/cancel`, `/direct`, `/go`, `/quality`, `/engine`, `/tasks`, `/reminders`, `/memory`, `/voice`, `/rentals`, `/reset`, `/help`. Anything else, just say it.

## Setup

1. **Create the bot.** In Telegram, message [@BotFather](https://t.me/BotFather), send `/newbot`, and copy the token.
2. **Get a free Gemini API key** at <https://aistudio.google.com/apikey>. You sign in with a Google account, and no credit card is needed.
3. **Configure.**
   ```bash
   cp .env.example .env    # then fill in TELEGRAM_BOT_TOKEN and GEMINI_API_KEY
   ```
4. **Install and run.**
   ```bash
   pip install -r requirements.txt   # ffmpeg is also needed for voice replies
   python main.py
   ```
5. **Lock it to you.** Message your bot. If `ALLOWED_USER_IDS` is set and you're not on the list, it replies with your Telegram user id. Put that id in `ALLOWED_USER_IDS` and restart. If the list is empty, anyone who finds the bot can use it and use up your free daily allowance.

Set `DEFAULT_TIMEZONE` (for example `Europe/London`) or tell the bot where you live, so reminder times are right.

## Forms

1. **Give it the form.** Send a PDF, a Word (.docx) file or a photo of a paper form, with a note like "fill this out". Or ask: "find the Wisconsin change of address form". It searches for the official source, tells you where it found the form, and downloads it once you say yes.
2. **It fills in what it can.** It uses your saved details (`/profile`), looks up public facts on the web (an agency's mailing address, a county code), and asks you for the rest. It saves your answers, so it doesn't ask again next time.
3. **You approve.** You see every value it's about to write, with Approve and Cancel buttons. Say what to change and it redoes it. Nothing is written until you tap Approve (or send `/approve`).
4. **You get the file.** The filled PDF or .docx comes back in the chat. Read it over, then sign and send it yourself. It never signs for you.

What it can fill:
- **Fillable PDFs** (most government, tax, bank and HR forms): fills the real form fields, check boxes and drop-downs.
- **Flat PDFs, scans and photos**: types the answers onto the page next to each label or on its blank line.
- **Word documents**: fills blanks (`_____`, `☐`) and empty table cells.

`/forms` lists your forms and filled copies. `/profile` shows your saved details, with ID numbers partly hidden. `/profile forget <field>` deletes one, or just tell it to change something.

**Privacy.** Your details are stored in the bot's own database, and are sent to Gemini (or to Claude when you're talking to 003) while it fills a form. Set `ALLOWED_USER_IDS` so only you can use the bot. Forms are kept in `FORMS_DIR`. On hosts without a permanent disk, such as Render's free tier, they're lost when the server restarts, so download the filled file when it arrives.

## Apartment alerts

- `/rentals` shows current matches, `/rentals new` only ones you haven't seen, `/rentals all` the full list.
- `/rentals on 8` sends new listings every day at 8:00 your time, and `/rentals off` stops them. `/rentals max 950` changes your budget, and `/rentals status` shows the current settings.
- You can also just ask, for example "find me a lower 1-bedroom under $900".
- **Area.** By default it searches around ZIP 54311, east Green Bay, within 8 miles. Listings that mention Humboldt, Mount Mary, St. Ann, Bellevue and similar names rank higher. Change this with the `RENTALS_*` variables in `.env.example`.
- **Facebook Marketplace.** Get an API key at <https://scrapecreators.com> and set `SCRAPECREATORS_API_KEY`. Each daily run uses one credit per query in `RENTALS_FB_QUERIES`, 3 by default, about 90 a month.
- **Surviving restarts.** Set `RENTAL_ALERT_CHAT_IDS` to your Telegram user id so the daily alert survives restarts on hosts without a permanent disk.

## Running modes

- `MODE=polling` (default): the bot pulls messages from Telegram. It works on any computer and needs no public URL.
- `MODE=webhook`: Telegram pushes messages to `WEBHOOK_URL/webhook`. Use this on a host with public HTTPS, such as Render, Railway or Fly. Start it with `uvicorn main:app --host 0.0.0.0 --port $PORT`. The bot registers the webhook on startup and checks Telegram's secret header on every request.

Data (conversations, memories, tasks, reminders) is kept in SQLite at `DB_PATH`. On hosts with temporary disks, point it at a persistent volume.

## How it works

| File | Role |
|---|---|
| `main.py` | FastAPI app: webhook endpoint, polling, reminder loop |
| `assistant/bot.py` | Turns Telegram messages, voice notes, files and commands into assistant turns; delivers reminders |
| `assistant/brain.py` | The Gemini loop: function calling, Google Search, page reading, voice transcription |
| `assistant/tools.py` | The assistant's tools: memory, to-dos, reminders, time zone, voice setting |
| `assistant/voice.py` | Voice replies (uses `onntyme_media/voiceover.py`) |
| `onntyme_media/` | Video making: script, scenes, voiceover, editing. [Details](onntyme_media/README.md) |
| `assistant/storage.py` | SQLite persistence |

Gemini sees the most recent 40 messages of each chat (`CONTEXT_MESSAGES`), and saved memories carry over into fresh conversations.

**Free limits:** Google's free tier caps requests per minute and per day, and the caps vary by model. Check your numbers in AI Studio. One message can take a few requests when the bot uses tools. If the bot hits a cap, it tells you to try again later. Google may use free-tier conversations to improve its products.

Run the tests with `pip install pytest && python -m pytest`.
