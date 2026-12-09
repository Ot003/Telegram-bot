package com.onntyme.zerozerothree

import android.Manifest
import android.app.SearchManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.net.Uri
import android.provider.AlarmClock
import android.provider.ContactsContract
import android.provider.MediaStore
import android.provider.Settings
import androidx.core.content.ContextCompat

/**
 * Things 003 does right on the phone, without asking the server: calls, texts, opening apps,
 * directions, timers, alarms, music and the flashlight. Anything else goes to 003's brain.
 *
 * [handle] returns what to say back, or null when the request isn't a phone action.
 */
object PhoneActions {

    private val CALL = Regex("""^(?:call|phone|dial|ring)\s+(.+)$""")
    private val TEXT = Regex("""^(?:text|message|send (?:a )?(?:text|message) to)\s+(.+?)\s+(?:saying|that says|that)\s+(.+)$""")
    private val OPEN = Regex("""^(?:open|launch|start)\s+(?:up\s+)?(?:the\s+|my\s+)?(.+?)(?:\s+app)?$""")
    private val NAVIGATE = Regex("""^(?:navigate|directions|get directions|take me|drive me|give me directions)\s+(?:to\s+)?(?:the\s+)?(.+)$""")
    private val TIMER = Regex("""^(?:set\s+)?(?:a\s+)?timer\s+(?:for\s+)?(.+)$""")
    private val ALARM = Regex("""^(?:set\s+(?:an?\s+|my\s+)?alarm|wake me up)\s+(?:for|at)\s+(.+)$""")
    private val TORCH = Regex("""^(?:turn\s+(on|off)\s+(?:the\s+|my\s+)?(?:flashlight|flash light|torch|light)|(?:flashlight|flash light|torch)\s+(on|off)|turn\s+(?:the\s+|my\s+)?(?:flashlight|flash light|torch)\s+(on|off))$""")
    private val PLAY = Regex("""^play\s+(.+?)(?:\s+on\s+(spotify|youtube music|youtube))?$""")

    fun handle(ctx: Context, said: String): String? {
        val t = said.trim().trimEnd('.', '!', '?').lowercase()

        TORCH.find(t)?.let { m ->
            val on = m.groupValues.drop(1).firstOrNull { it.isNotEmpty() } == "on"
            return torch(ctx, on)
        }
        TIMER.find(t)?.let { m ->
            val seconds = parseDuration(m.groupValues[1]) ?: return null
            return launch(ctx, Intent(AlarmClock.ACTION_SET_TIMER)
                .putExtra(AlarmClock.EXTRA_LENGTH, seconds)
                .putExtra(AlarmClock.EXTRA_SKIP_UI, true), "Timer set for ${describe(seconds)}.")
        }
        ALARM.find(t)?.let { m ->
            val (h, min) = parseClock(m.groupValues[1]) ?: return null
            return launch(ctx, Intent(AlarmClock.ACTION_SET_ALARM)
                .putExtra(AlarmClock.EXTRA_HOUR, h)
                .putExtra(AlarmClock.EXTRA_MINUTES, min)
                .putExtra(AlarmClock.EXTRA_SKIP_UI, true), "Alarm set for ${clock(h, min)}.")
        }
        CALL.find(t)?.let { m -> return call(ctx, m.groupValues[1]) }
        TEXT.find(t)?.let { m -> return text(ctx, m.groupValues[1], said.trim().let { orig ->
            // keep the message's original capitalisation
            val i = orig.lowercase().lastIndexOf(m.groupValues[2])
            if (i >= 0) orig.substring(i, i + m.groupValues[2].length) else m.groupValues[2]
        }) }
        NAVIGATE.find(t)?.let { m ->
            val place = m.groupValues[1]
            return launch(ctx, Intent(Intent.ACTION_VIEW, Uri.parse("google.navigation:q=" + Uri.encode(place))),
                "Getting directions to $place.")
                ?: launch(ctx, Intent(Intent.ACTION_VIEW, Uri.parse("geo:0,0?q=" + Uri.encode(place))),
                    "Here's $place on the map.")
        }
        PLAY.find(t)?.let { m -> return play(ctx, m.groupValues[1], m.groupValues[2]) }
        OPEN.find(t)?.let { m -> return open(ctx, m.groupValues[1]) }
        return null
    }

    // ---------- actions ----------

    private fun canStartActivities(ctx: Context) = Settings.canDrawOverlays(ctx)

    /** Starts an activity from the background service. Returns [ok], or null if nothing on the phone handles it. */
    private fun launch(ctx: Context, intent: Intent, ok: String): String? {
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        if (intent.resolveActivity(ctx.packageManager) == null) return null
        if (!canStartActivities(ctx) && intent.action != AlarmClock.ACTION_SET_TIMER &&
            intent.action != AlarmClock.ACTION_SET_ALARM) {
            return "I need permission to open things for you. Open the 003 app and tap Allow 003 to open apps."
        }
        return try {
            ctx.startActivity(intent)
            ok
        } catch (e: Exception) {
            null
        }
    }

    private fun call(ctx: Context, who: String): String {
        val number = phoneNumberFor(ctx, who)
            ?: return if (!granted(ctx, Manifest.permission.READ_CONTACTS))
                "I can't see your contacts yet. Open the 003 app and allow contacts."
            else "I couldn't find $who in your contacts."
        val direct = granted(ctx, Manifest.permission.CALL_PHONE)
        val intent = Intent(if (direct) Intent.ACTION_CALL else Intent.ACTION_DIAL, Uri.parse("tel:" + Uri.encode(number.second)))
        return launch(ctx, intent, "Calling ${number.first}.") ?: "I couldn't start the call."
    }

    private fun text(ctx: Context, who: String, message: String): String {
        val number = phoneNumberFor(ctx, who) ?: return "I couldn't find $who in your contacts."
        val intent = Intent(Intent.ACTION_SENDTO, Uri.parse("smsto:" + Uri.encode(number.second)))
            .putExtra("sms_body", message)
        return launch(ctx, intent, "I wrote the text to ${number.first}. Tap send when you're ready.")
            ?: "I couldn't open your messages app."
    }

    private fun open(ctx: Context, name: String): String? {
        val pm = ctx.packageManager
        val launcher = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val apps = pm.queryIntentActivities(launcher, 0)
        val wanted = name.replace(" ", "")
        val match = apps.firstOrNull { it.loadLabel(pm).toString().lowercase().replace(" ", "") == wanted }
            ?: apps.firstOrNull { it.loadLabel(pm).toString().lowercase().replace(" ", "").startsWith(wanted) }
            ?: apps.firstOrNull { wanted.length >= 4 && it.loadLabel(pm).toString().lowercase().replace(" ", "").contains(wanted) }
            ?: return null  // not an app name: let 003 handle it ("open a savings account"...)
        val intent = pm.getLaunchIntentForPackage(match.activityInfo.packageName) ?: return null
        return launch(ctx, intent, "Opening ${match.loadLabel(pm)}.")
    }

    private fun play(ctx: Context, what: String, where: String): String? {
        val intent = when (where) {
            "youtube" -> Intent(Intent.ACTION_SEARCH).setPackage("com.google.android.youtube").putExtra("query", what)
            else -> Intent(MediaStore.INTENT_ACTION_MEDIA_PLAY_FROM_SEARCH)
                .putExtra(SearchManager.QUERY, what)
                .putExtra(MediaStore.EXTRA_MEDIA_FOCUS, "vnd.android.cursor.item/*")
                .also {
                    when (where) {
                        "spotify" -> it.setPackage("com.spotify.music")
                        "youtube music" -> it.setPackage("com.google.android.apps.youtube.music")
                    }
                }
        }
        return launch(ctx, intent, "Playing $what.")
    }

    private fun torch(ctx: Context, on: Boolean): String {
        val cm = ctx.getSystemService(Context.CAMERA_SERVICE) as CameraManager
        return try {
            val id = cm.cameraIdList.firstOrNull {
                cm.getCameraCharacteristics(it).get(CameraCharacteristics.FLASH_INFO_AVAILABLE) == true
            } ?: return "This phone doesn't have a flashlight I can use."
            cm.setTorchMode(id, on)
            if (on) "Flashlight on." else "Flashlight off."
        } catch (e: Exception) {
            "I couldn't switch the flashlight."
        }
    }

    // ---------- helpers ----------

    private fun granted(ctx: Context, perm: String) =
        ContextCompat.checkSelfPermission(ctx, perm) == PackageManager.PERMISSION_GRANTED

    /** (display name, number) for a spoken name or number. */
    private fun phoneNumberFor(ctx: Context, who: String): Pair<String, String>? {
        val digits = who.filter { it.isDigit() || it == '+' }
        if (digits.count { it.isDigit() } >= 3) return who to digits
        if (!granted(ctx, Manifest.permission.READ_CONTACTS)) return null
        val name = who.removePrefix("my ").trim()
        val phone = ContactsContract.CommonDataKinds.Phone.CONTENT_URI
        val cols = arrayOf(ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME,
                           ContactsContract.CommonDataKinds.Phone.NUMBER,
                           ContactsContract.CommonDataKinds.Phone.IS_SUPER_PRIMARY)
        // exact name first, then names that start with it ("mom" -> "Mom 📱"), then anywhere in the name
        for (pattern in listOf(name, "$name%", "%$name%")) {
            ctx.contentResolver.query(phone, cols, "${ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME} LIKE ?",
                arrayOf(pattern), "${ContactsContract.CommonDataKinds.Phone.IS_SUPER_PRIMARY} DESC")?.use { c ->
                if (c.moveToFirst()) return c.getString(0) to c.getString(1)
            }
        }
        return null
    }

    private val WORD_NUMBERS = mapOf(
        "forty-five" to 45, "forty five" to 45, "a" to 1, "an" to 1, "one" to 1, "two" to 2, "three" to 3, "four" to 4, "five" to 5, "six" to 6,
        "seven" to 7, "eight" to 8, "nine" to 9, "ten" to 10, "fifteen" to 15, "twenty" to 20, "thirty" to 30,
        "forty" to 40, "sixty" to 60, "ninety" to 90)

    /** "5 minutes", "1 hour 30 minutes", "ninety seconds", "half an hour" -> seconds */
    fun parseDuration(s: String): Int? {
        var text = s.lowercase()
        if ("half an hour" in text) text = text.replace("half an hour", "30 minutes")
        for ((w, n) in WORD_NUMBERS) text = text.replace(Regex("""\b$w\b"""), n.toString())
        var total = 0
        var found = false
        Regex("""(\d+(?:\.\d+)?)\s*(hours?|hrs?|minutes?|mins?|seconds?|secs?)""").findAll(text).forEach { m ->
            val n = m.groupValues[1].toDouble()
            total += when (m.groupValues[2][0]) {
                'h' -> (n * 3600).toInt()
                'm' -> (n * 60).toInt()
                else -> n.toInt()
            }
            found = true
        }
        return if (found && total > 0) total else null
    }

    /** "7:30 am", "6 pm", "7 30 a.m.", "noon" -> (hour 0-23, minute) */
    fun parseClock(s: String): Pair<Int, Int>? {
        val t = s.lowercase().replace(".", "").trim()
        if (t.startsWith("noon")) return 12 to 0
        if (t.startsWith("midnight")) return 0 to 0
        val m = Regex("""(\d{1,2})(?::|\s)?(\d{2})?\s*(am|pm|in the morning|in the evening|at night|tonight)?""").find(t)
            ?: return null
        var h = m.groupValues[1].toInt()
        val min = m.groupValues[2].ifEmpty { "0" }.toInt()
        val suffix = m.groupValues[3]
        if (h > 23 || min > 59) return null
        if ((suffix == "pm" || suffix == "in the evening" || suffix == "at night" || suffix == "tonight") && h < 12) h += 12
        if ((suffix == "am" || suffix == "in the morning") && h == 12) h = 0
        return h to min
    }

    private fun describe(seconds: Int): String {
        val h = seconds / 3600
        val m = (seconds % 3600) / 60
        val s = seconds % 60
        return listOfNotNull(
            if (h > 0) "$h hour" + (if (h > 1) "s" else "") else null,
            if (m > 0) "$m minute" + (if (m > 1) "s" else "") else null,
            if (s > 0) "$s second" + (if (s > 1) "s" else "") else null,
        ).joinToString(" ")
    }

    private fun clock(h: Int, m: Int): String {
        val hour12 = if (h % 12 == 0) 12 else h % 12
        val ampm = if (h < 12) "AM" else "PM"
        return if (m == 0) "$hour12 $ampm" else "$hour12:${m.toString().padStart(2, '0')} $ampm"
    }
}
