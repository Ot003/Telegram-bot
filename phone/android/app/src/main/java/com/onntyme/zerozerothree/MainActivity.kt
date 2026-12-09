package com.onntyme.zerozerothree

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.core.content.ContextCompat

/** Setup screen: server address and key, start/stop, permissions, and a box to test 003 by typing. */
class MainActivity : Activity() {

    private lateinit var prefs: Prefs
    private lateinit var status: TextView
    private lateinit var startStop: Button
    private lateinit var overlayBtn: Button
    private lateinit var batteryBtn: Button
    private lateinit var log: TextView
    private val refresh: () -> Unit = { runOnUiThread { render() } }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = Prefs(this)
        setContentView(buildUi())
        handleIntent(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleIntent(intent)
    }

    override fun onResume() {
        super.onResume()
        WakeService.listeners.add(refresh)
        render()
    }

    override fun onPause() {
        WakeService.listeners.remove(refresh)
        super.onPause()
    }

    private fun handleIntent(intent: Intent?) {
        // one-tap setup link: agent003://setup?key=...&url=...
        intent?.data?.takeIf { it.scheme == "agent003" }?.let { link ->
            link.getQueryParameter("key")?.takeIf { it.isNotBlank() }?.let { prefs.apiKey = it }
            link.getQueryParameter("url")?.takeIf { it.startsWith("https://") }?.let { prefs.serverUrl = it }
            setContentView(buildUi())
            toast("003 is set up. Starting…")
            startListening()
            return
        }
        when (intent?.action) {
            // the assist gesture (long-press home) or the "tap to start" notification
            Intent.ACTION_ASSIST -> if (ready()) { WakeService.talkNow(this); moveTaskToBack(true) }
            ACTION_START -> if (ready()) WakeService.start(this)
        }
    }

    // ---------- actions ----------

    private fun ready(): Boolean {
        if (!prefs.configured) {
            toast("Enter the server address and key first.")
            return false
        }
        val needed = mutableListOf(Manifest.permission.RECORD_AUDIO)
        if (Build.VERSION.SDK_INT >= 33) needed += Manifest.permission.POST_NOTIFICATIONS
        val missing = needed.filter { ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED }
        if (missing.isNotEmpty()) {
            requestPermissions((missing + listOf(Manifest.permission.CALL_PHONE, Manifest.permission.READ_CONTACTS))
                .toTypedArray(), REQ_PERMS)
            return false
        }
        return true
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != REQ_PERMS) return
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            startListening()
        } else {
            toast("003 needs the microphone to hear you.")
        }
    }

    private fun startListening() {
        if (!ready()) return
        prefs.enabled = true
        WakeService.start(this)
        render()
    }

    private fun stopListening() {
        prefs.enabled = false
        WakeService.stop(this)
        render()
    }

    @SuppressLint("BatteryLife")
    private fun askBattery() {
        startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName")))
    }

    private fun askOverlay() {
        startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName")))
    }

    private fun testTyped(text: String) {
        if (text.isBlank()) return
        if (!prefs.configured) { toast("Enter the server address and key first."); return }
        log.text = "You: $text\n003: thinking…"
        Thread {
            val reply = PhoneActions.handle(this, text) ?: try {
                Agent003Client(prefs).ask(text)
            } catch (e: Exception) {
                e.message ?: "Something went wrong."
            }
            runOnUiThread { log.text = "You: $text\n003: $reply" }
        }.start()
    }

    // ---------- screen ----------

    private fun render() {
        val running = WakeService.running
        status.text = if (running) WakeService.current.label else "Off"
        status.setTextColor(if (running && WakeService.current != WakeService.State.ERROR) GOLD else Color.LTGRAY)
        startStop.text = if (running) "Stop listening" else "Start listening for \"003\""
        overlayBtn.visibility = if (Settings.canDrawOverlays(this)) View.GONE else View.VISIBLE
        val pm = getSystemService(POWER_SERVICE) as PowerManager
        batteryBtn.visibility = if (pm.isIgnoringBatteryOptimizations(packageName)) View.GONE else View.VISIBLE
        if (running && WakeService.lastHeard.isNotEmpty()) {
            log.text = "You: ${WakeService.lastHeard}\n003: ${WakeService.lastReply}"
        }
    }

    private fun buildUi(): View {
        val pad = dp(20)
        val col = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad * 2, pad, pad)
            setBackgroundColor(Color.rgb(11, 11, 15))
        }

        col.addView(TextView(this).apply {
            text = "003"
            textSize = 48f
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(GOLD)
            gravity = Gravity.CENTER
        })
        status = TextView(this).apply {
            textSize = 18f
            gravity = Gravity.CENTER
            setPadding(0, 0, 0, pad)
        }
        col.addView(status)

        startStop = button("") { if (WakeService.running) stopListening() else startListening() }
        col.addView(startStop)
        col.addView(button("Talk now") { if (ready()) { if (!WakeService.running) prefs.enabled = true; WakeService.talkNow(this) } })
        overlayBtn = button("Allow 003 to open apps and make calls") { askOverlay() }
        col.addView(overlayBtn)
        batteryBtn = button("Keep 003 running (battery setting)") { askBattery() }
        col.addView(batteryBtn)

        col.addView(label("Server address"))
        val url = edit(prefs.serverUrl, "https://your-bot.onrender.com", InputType.TYPE_TEXT_VARIATION_URI)
        col.addView(url)
        col.addView(label("Phone key (PHONE_API_KEY on the server)"))
        val key = edit(prefs.apiKey, "the same key as on the server", InputType.TYPE_TEXT_VARIATION_PASSWORD)
        col.addView(key)
        val follow = CheckBox(this).apply {
            text = "Keep listening for a follow-up after 003 answers"
            setTextColor(Color.WHITE)
            isChecked = prefs.followUp
            setOnCheckedChangeListener { _, on -> prefs.followUp = on }
        }
        col.addView(follow)
        col.addView(button("Save") {
            prefs.serverUrl = url.text.toString()
            prefs.apiKey = key.text.toString()
            toast(if (prefs.configured) "Saved." else "Enter both the address (starting with https://) and the key.")
        })

        col.addView(label("Try it by typing"))
        val typed = edit("", "e.g. what's on my to-do list?", InputType.TYPE_TEXT_FLAG_CAP_SENTENCES)
        col.addView(typed)
        col.addView(button("Send to 003") {
            prefs.serverUrl = url.text.toString()
            prefs.apiKey = key.text.toString()
            testTyped(typed.text.toString())
        })
        log = TextView(this).apply {
            setTextColor(Color.WHITE)
            textSize = 16f
            setPadding(0, pad / 2, 0, pad)
            setTextIsSelectable(true)
        }
        col.addView(log)

        col.addView(TextView(this).apply {
            setTextColor(Color.GRAY)
            textSize = 14f
            text = "Say \"003\", wait for the beep, then talk. Examples:\n" +
                "• \"What's the weather this weekend?\"\n" +
                "• \"Remind me at 6 to call the landlord\"\n" +
                "• \"Call Mom\" · \"Text Jay saying I'm on my way\"\n" +
                "• \"Set a timer for 10 minutes\" · \"Wake me up at 7\"\n" +
                "• \"Open Spotify\" · \"Play Drake on Spotify\"\n" +
                "• \"Directions to Lambeau Field\" · \"Flashlight on\"\n" +
                "Say \"never mind\" or stay quiet to end the conversation."
        })

        return ScrollView(this).apply {
            setBackgroundColor(Color.rgb(11, 11, 15))
            addView(col, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        }
    }

    private fun button(text: String, onClick: () -> Unit) = Button(this).apply {
        this.text = text
        isAllCaps = false
        setOnClickListener { onClick() }
        layoutParams = LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = dp(6) }
    }

    private fun label(text: String) = TextView(this).apply {
        this.text = text
        setTextColor(Color.LTGRAY)
        setPadding(0, dp(16), 0, 0)
    }

    private fun edit(value: String, hint: String, type: Int) = EditText(this).apply {
        setText(value)
        this.hint = hint
        setTextColor(Color.WHITE)
        setHintTextColor(Color.DKGRAY)
        inputType = InputType.TYPE_CLASS_TEXT or type
        isSingleLine = true
    }

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()
    private fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_LONG).show()

    companion object {
        const val ACTION_START = "com.onntyme.zerozerothree.START"
        private const val REQ_PERMS = 1
        private val GOLD = Color.rgb(212, 175, 55)
    }
}
