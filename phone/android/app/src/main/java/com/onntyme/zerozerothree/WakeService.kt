package com.onntyme.zerozerothree

import android.Manifest
import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.media.AudioManager
import android.media.ToneGenerator
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.speech.RecognitionListener as AndroidRecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import org.json.JSONObject
import org.vosk.LibVosk
import org.vosk.LogLevel
import org.vosk.Model
import org.vosk.Recognizer
import org.vosk.android.RecognitionListener
import org.vosk.android.SpeechService
import org.vosk.android.StorageService
import java.util.Locale

/**
 * Runs in the background with a notification showing. It listens for "003" with an offline speech
 * model (nothing is sent anywhere while it waits), then beeps, listens to your request, does it on
 * the phone or asks the 003 server, and speaks the answer.
 */
class WakeService : Service() {

    enum class State(val label: String) {
        STARTING("Starting…"),
        WAITING("Listening for \"003\""),
        LISTENING("Go ahead, I'm listening"),
        THINKING("Thinking…"),
        SPEAKING("Speaking"),
        ERROR("Problem — open the app"),
    }

    private val main = Handler(Looper.getMainLooper())
    private lateinit var prefs: Prefs
    private lateinit var client: Agent003Client

    private var model: Model? = null
    private var wakeListener: SpeechService? = null
    private var recognizer: SpeechRecognizer? = null
    private var tts: TextToSpeech? = null
    private var ttsReady = false
    private var wakeLock: PowerManager.WakeLock? = null
    private var state = State.STARTING
    private var followUps = 0
    private var talkWhenReady = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        prefs = Prefs(this)
        client = Agent003Client(prefs)
        createChannels(this)
        try {
            ServiceCompat.startForeground(this, NOTIFY_ID, buildNotification(State.STARTING),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        } catch (e: Exception) {
            Log.w(TAG, "Not allowed to start listening from the background", e)
            notifyTapToStart(this)
            stopSelf()
            return
        }
        running = true
        wakeLock = (getSystemService(POWER_SERVICE) as PowerManager)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "agent003:listening").apply { acquire() }
        tts = TextToSpeech(this) { status ->
            ttsReady = status == TextToSpeech.SUCCESS
            if (ttsReady) tts?.language = Locale.getDefault()
        }
        tts?.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(id: String?) {}
            override fun onDone(id: String?) { main.post { afterSpeaking(id) } }
            @Deprecated("Deprecated in Java")
            override fun onError(id: String?) { main.post { afterSpeaking(id) } }
        })
        loadModel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                prefs.enabled = false
                stopSelf()
            }
            ACTION_TALK -> main.post {
                when (state) {
                    State.WAITING, State.ERROR -> onWake()
                    State.STARTING -> talkWhenReady = true
                    else -> {}
                }
            }
        }
        return START_STICKY
    }

    override fun onDestroy() {
        running = false
        main.removeCallbacksAndMessages(null)
        stopWakeListener()
        recognizer?.destroy()
        recognizer = null
        tts?.shutdown()
        model?.close()
        wakeLock?.let { if (it.isHeld) it.release() }
        setState(State.STARTING, notify = false)
        super.onDestroy()
    }

    // ---------- 1. waiting for "003" (offline) ----------

    private fun loadModel() {
        LibVosk.setLogLevel(LogLevel.WARNINGS)
        StorageService.unpack(this, "model-en-us", "model",
            { m: Model ->
                model = m
                startWakeListener()
            },
            { e: java.io.IOException ->
                Log.e(TAG, "Couldn't load the speech model", e)
                setState(State.ERROR)
            })
    }

    private fun startWakeListener() {
        val m = model ?: run { setState(State.ERROR); return }
        if (!hasMic()) { setState(State.ERROR); return }
        stopWakeListener()
        try {
            val rec = Recognizer(m, SAMPLE_RATE, WAKE_GRAMMAR)
            wakeListener = SpeechService(rec, SAMPLE_RATE).also { it.startListening(wakeHandler) }
            followUps = 0
            setState(State.WAITING)
            if (talkWhenReady) {
                talkWhenReady = false
                onWake()
            }
        } catch (e: Exception) {
            Log.e(TAG, "Couldn't start the wake-word listener", e)
            setState(State.ERROR)
            main.postDelayed({ startWakeListener() }, 5_000)
        }
    }

    private fun stopWakeListener() {
        wakeListener?.let {
            it.stop()
            it.shutdown()
        }
        wakeListener = null
    }

    private val wakeHandler = object : RecognitionListener {
        override fun onPartialResult(hypothesis: String?) = check(hypothesis, "partial")
        override fun onResult(hypothesis: String?) = check(hypothesis, "text")
        override fun onFinalResult(hypothesis: String?) = check(hypothesis, "text")
        override fun onError(exception: Exception?) {
            Log.w(TAG, "Wake listener error", exception)
            main.postDelayed({ if (state == State.WAITING) startWakeListener() }, 2_000)
        }
        override fun onTimeout() {
            main.post { if (state == State.WAITING) startWakeListener() }
        }

        private fun check(hypothesis: String?, key: String) {
            val heard = try { JSONObject(hypothesis ?: return).optString(key) } catch (e: Exception) { return }
            if (WAKE_PHRASES.any { heard.contains(it) }) main.post { if (state == State.WAITING) onWake() }
        }
    }

    // ---------- 2. listening to the request ----------

    private fun onWake() {
        stopWakeListener()
        setState(State.LISTENING)
        beep()
        main.postDelayed({ listenForRequest(followUp = false) }, 250)
    }

    private fun listenForRequest(followUp: Boolean) {
        if (!SpeechRecognizer.isRecognitionAvailable(this)) {
            say("This phone has no speech recognition. Install the Google app.", thenListen = false)
            return
        }
        setState(State.LISTENING)
        recognizer?.destroy()
        recognizer = SpeechRecognizer.createSpeechRecognizer(this).apply {
            setRecognitionListener(object : AndroidRecognitionListener {
                override fun onResults(results: Bundle?) {
                    val text = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull()
                    if (text.isNullOrBlank()) nothingHeard(followUp) else handleRequest(text)
                }
                override fun onError(error: Int) {
                    Log.i(TAG, "Recognizer error $error")
                    when (error) {
                        SpeechRecognizer.ERROR_NO_MATCH, SpeechRecognizer.ERROR_SPEECH_TIMEOUT -> nothingHeard(followUp)
                        SpeechRecognizer.ERROR_NETWORK, SpeechRecognizer.ERROR_NETWORK_TIMEOUT ->
                            say("I can't hear you properly without internet.", thenListen = false)
                        else -> nothingHeard(followUp)
                    }
                }
                override fun onReadyForSpeech(params: Bundle?) {}
                override fun onBeginningOfSpeech() {}
                override fun onRmsChanged(rmsdB: Float) {}
                override fun onBufferReceived(buffer: ByteArray?) {}
                override fun onEndOfSpeech() {}
                override fun onPartialResults(partialResults: Bundle?) {}
                override fun onEvent(eventType: Int, params: Bundle?) {}
            })
            startListening(Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE, Locale.getDefault().toLanguageTag())
                .putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
                .putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS, 1500L)
                .putExtra(RecognizerIntent.EXTRA_CALLING_PACKAGE, packageName))
        }
    }

    private fun nothingHeard(followUp: Boolean) {
        recognizer?.destroy()
        recognizer = null
        if (followUp) startWakeListener()  // conversation's over: back to waiting for "003"
        else say("I didn't catch that.", thenListen = false)
    }

    // ---------- 3. doing it ----------

    private fun handleRequest(said: String) {
        recognizer?.destroy()
        recognizer = null
        lastHeard = said
        val clean = said.trim().lowercase().trimEnd('.', '!', '?')
        if (clean in STOP_WORDS) {
            say("Okay.", thenListen = false)
            return
        }
        PhoneActions.handle(this, said)?.let {
            say(it, thenListen = false)
            return
        }
        setState(State.THINKING)
        Thread {
            val reply = try {
                client.ask(said)
            } catch (e: Agent003Client.Failure) {
                e.message ?: "Something went wrong."
            } catch (e: Exception) {
                Log.e(TAG, "Asking 003 failed", e)
                "Something went wrong talking to the server."
            }
            main.post { say(reply, thenListen = prefs.followUp) }
        }.start()
    }

    // ---------- 4. answering out loud ----------

    private fun say(text: String, thenListen: Boolean) {
        lastReply = text
        setState(State.SPEAKING)
        val id = if (thenListen) UTTERANCE_FOLLOW_UP else UTTERANCE_DONE
        val engine = tts
        if (engine == null || !ttsReady) {
            afterSpeaking(id)
            return
        }
        val params = Bundle().apply { putInt(TextToSpeech.Engine.KEY_PARAM_STREAM, AudioManager.STREAM_MUSIC) }
        // long answers are split so each piece stays under the engine's limit
        val chunks = text.chunked(TextToSpeech.getMaxSpeechInputLength() - 100)
        chunks.forEachIndexed { i, chunk ->
            engine.speak(chunk, if (i == 0) TextToSpeech.QUEUE_FLUSH else TextToSpeech.QUEUE_ADD, params,
                if (i == chunks.lastIndex) id else "part$i")
        }
    }

    private fun afterSpeaking(id: String?) {
        if (state != State.SPEAKING) return
        when (id) {
            UTTERANCE_FOLLOW_UP -> if (followUps++ < MAX_FOLLOW_UPS) {
                beep()
                main.postDelayed({ listenForRequest(followUp = true) }, 250)
            } else startWakeListener()
            UTTERANCE_DONE -> startWakeListener()
            else -> {} // a middle piece of a long answer finished
        }
    }

    // ---------- helpers ----------

    private fun beep() {
        try {
            ToneGenerator(AudioManager.STREAM_MUSIC, 70).apply {
                startTone(ToneGenerator.TONE_PROP_BEEP, 150)
                main.postDelayed({ release() }, 400)
            }
        } catch (e: Exception) { /* no beep is fine */ }
    }

    private fun hasMic() = ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
        PackageManager.PERMISSION_GRANTED

    private fun setState(s: State, notify: Boolean = true) {
        state = s
        current = s
        if (notify) {
            (getSystemService(NOTIFICATION_SERVICE) as NotificationManager).notify(NOTIFY_ID, buildNotification(s))
        }
        listeners.forEach { it() }
    }

    private fun buildNotification(s: State): Notification {
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val talk = PendingIntent.getService(this, 1, Intent(this, WakeService::class.java).setAction(ACTION_TALK),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val stop = PendingIntent.getService(this, 2, Intent(this, WakeService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        return NotificationCompat.Builder(this, CHANNEL_LISTENING)
            .setSmallIcon(R.drawable.ic_notify)
            .setContentTitle("003")
            .setContentText(s.label)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setContentIntent(open)
            .addAction(0, "Talk", talk)
            .addAction(0, "Stop", stop)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .build()
    }

    companion object {
        private const val TAG = "003"
        private const val SAMPLE_RATE = 16000f
        private const val NOTIFY_ID = 3
        private const val TAP_NOTIFY_ID = 4
        private const val CHANNEL_LISTENING = "listening"
        private const val CHANNEL_ALERTS = "alerts"
        private const val UTTERANCE_FOLLOW_UP = "reply-then-listen"
        private const val UTTERANCE_DONE = "reply"
        private const val MAX_FOLLOW_UPS = 5
        const val ACTION_TALK = "com.onntyme.zerozerothree.TALK"
        const val ACTION_STOP = "com.onntyme.zerozerothree.STOP"

        /** Ways the offline model hears "003". "[unk]" soaks up every other word so they don't match. */
        private val WAKE_PHRASES = listOf("zero zero three", "oh oh three", "double oh three", "o o three")
        private val WAKE_GRAMMAR = (WAKE_PHRASES + "[unk]").joinToString(",", "[", "]") { "\"$it\"" }
        private val STOP_WORDS = setOf("never mind", "nevermind", "cancel", "stop", "nothing", "that's all",
            "that's it", "no", "no thanks", "no thank you", "thank you", "thanks", "goodbye", "bye")

        // shown in the app
        @Volatile var running = false
        @Volatile var current = State.STARTING
        @Volatile var lastHeard = ""
        @Volatile var lastReply = ""
        val listeners = mutableSetOf<() -> Unit>()

        fun start(context: Context) {
            ContextCompat.startForegroundService(context, Intent(context, WakeService::class.java))
        }

        fun talkNow(context: Context) {
            ContextCompat.startForegroundService(context,
                Intent(context, WakeService::class.java).setAction(ACTION_TALK))
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, WakeService::class.java))
        }

        fun createChannels(context: Context) {
            val nm = context.getSystemService(NOTIFICATION_SERVICE) as NotificationManager
            nm.createNotificationChannel(NotificationChannel(CHANNEL_LISTENING, "Listening for 003",
                NotificationManager.IMPORTANCE_LOW))
            nm.createNotificationChannel(NotificationChannel(CHANNEL_ALERTS, "003 needs you",
                NotificationManager.IMPORTANCE_HIGH))
        }

        @SuppressLint("MissingPermission")
        fun notifyTapToStart(context: Context) {
            createChannels(context)
            val open = PendingIntent.getActivity(context, 0,
                Intent(context, MainActivity::class.java).setAction(MainActivity.ACTION_START),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
            val n = NotificationCompat.Builder(context, CHANNEL_ALERTS)
                .setSmallIcon(R.drawable.ic_notify)
                .setContentTitle("003 is off")
                .setContentText("Tap to start listening for \"003\" again.")
                .setContentIntent(open)
                .setAutoCancel(true)
                .build()
            try {
                (context.getSystemService(NOTIFICATION_SERVICE) as NotificationManager).notify(TAP_NOTIFY_ID, n)
            } catch (e: SecurityException) { /* notifications turned off */ }
        }
    }
}
