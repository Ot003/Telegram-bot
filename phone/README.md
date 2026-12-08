# 003 on your phone

Say **"003"**, wait for the beep, and say what you want. 003 does it on the phone (calls, texts, timers, apps) or works it out on the server (questions, research, reminders, your to-do list, apartment search) and answers out loud. It shares memories, tasks and reminders with 003 in Telegram, and each phone conversation is copied into your Telegram chat so you have a record.

## 1. Server (once)

The phone talks to the same server as the Telegram bot, so 003 needs `ANTHROPIC_API_KEY` set already.

1. Make up a long random password, for example 30+ letters and numbers. This is your **phone key**.
2. In Render → your service → **Environment**, add `PHONE_API_KEY` with that phone key, and save. Render restarts the bot.
3. Your **server address** is the URL at the top of the Render page, such as `https://onntyme-assistant.onrender.com`.

Optional settings:
- `PHONE_MIRROR_TO_TELEGRAM=0` stops the copy into Telegram.
- `PHONE_CHAT_ID` is the Telegram user id whose memories the phone uses. It defaults to the first id in `ALLOWED_USER_IDS`.

## 2. Android: always listening for "003"

**Install**
1. Get **003.apk** onto the phone. The GitHub Actions workflow publishes it at <https://github.com/ot003/telegram-bot/releases/tag/003-android>, or build it yourself (below).
2. Open the download. Android asks to allow installs from your browser: allow it, then tap **Install**. Play Protect may warn that it doesn't know the app. Tap **More details → Install anyway**.

**Set up**
1. Open **003**. Enter the server address and phone key, then tap **Save**.
2. Type a test message, such as "are you there?", and tap **Send to 003**. An answer means the connection works.
3. Tap **Start listening for "003"** and allow the microphone, notifications, phone calls and contacts.
4. Tap **Allow 003 to open apps and make calls** and switch it on. Android only lets an app open other apps from the background with this.
5. Tap **Keep 003 running** and choose **Allow**, so battery saving doesn't stop it.

A "003 · Listening" notification stays while it runs. Use its **Talk** button to skip the wake word, or **Stop** to turn it off. It starts again after a restart. On Android 15 and later, Android makes you tap a notification once after each restart.

**How it works.** Listening for "003" happens entirely on the phone with an offline speech model, so nothing is recorded or sent while it waits. After the beep, your request goes through Google speech recognition, then to the server. After an answer it listens a few more seconds for a follow-up. Say "never mind" or stay quiet to end the conversation.

**Done on the phone, no server needed**

| Say | Does |
|---|---|
| "Call Mom" / "Call 920 555 0100" | Places the call |
| "Text Jay saying I'm on my way" | Writes the text, you tap send |
| "Open Spotify" | Opens the app |
| "Play Drake on Spotify" | Plays it |
| "Directions to Lambeau Field" | Starts navigation |
| "Set a timer for 10 minutes" / "Wake me up at 6:30" | Timer / alarm |
| "Flashlight on" | Flashlight |

Everything else goes to 003 on the server.

**Tips**
- Samsung: Settings → Battery → Background usage limits → **Never sleeping apps** → add 003. Otherwise One UI may stop it.
- Long-press home and choose 003 as your assistant (Settings → Apps → Default apps → Digital assistant app) to talk without the wake word.
- Listening all day uses some battery, about as much as music streaming with the screen off.

**Updates.** Each change to the app builds a new `003.apk` on the same page. Builds are signed with a temporary key unless you set the signing secrets below, so Android may refuse to install an update over the old app. If it does, uninstall 003 first. Your settings need re-entering.

To sign every build with the same key (updates install over the old app): create a keystore once with `keytool -genkeypair -v -keystore 003.jks -alias 003 -keyalg RSA -keysize 2048 -validity 10000`, then add the GitHub repository secrets `ANDROID_KEYSTORE_BASE64` (the output of `base64 -w0 003.jks`), `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS` (`003`) and `ANDROID_KEY_PASSWORD`.

**Building it yourself.** Install the Android SDK, put the [small English Vosk model](https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip) in `phone/android/app/src/main/assets/model-en-us/` with a `uuid` file inside it containing `small-en-us-0.15`, then run `gradle assembleRelease` in `phone/android`. The APK is at `app/build/outputs/apk/release/app-release.apk`.

## 3. iPhone: "Hey Siri, 003"

Apple doesn't let apps listen in the background, so Siri does the listening. You make a Shortcut named **003**, and saying **"Hey Siri, 003"** runs it.

1. Open **Shortcuts** → **+** → name it **003**.
2. Add **Dictate Text**. Set *Stop Listening* to **After Pause**.
3. Add **Get Contents of URL**:
   - URL: `https://YOUR-SERVER/api/003`
   - Method: **POST**
   - Headers: `Authorization` = `Bearer YOUR-PHONE-KEY`
   - Request Body: **JSON**, with fields `text` (Text) = **Dictated Text**, and `device` (Text) = `iPhone`
4. Add **Get Dictionary Value**: get the value for `reply` in **Contents of URL**.
5. Add **Speak Text**: speak **Dictionary Value**.
6. Optional, for a back-and-forth: add **Run Shortcut** → **003** at the end. Each answer then listens again. Say "stop" to Siri to end it.

Say **"Hey Siri, 003"**, then your request after the dictation chime. It also works from the Lock Screen, CarPlay and AirPods. To skip "Hey Siri", assign the shortcut to the **Action button** (iPhone 15 Pro and later) or to **Back Tap** (Settings → Accessibility → Touch → Back Tap).

## Server API

`POST /api/003` with header `Authorization: Bearer <PHONE_API_KEY>` and body `{"text": "...", "device": "..."}` returns `{"reply": "<plain text to speak>", "reply_html": "<Telegram-formatted reply>"}`.
