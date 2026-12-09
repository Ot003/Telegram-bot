package com.onntyme.zerozerothree

import android.content.Context

/** Settings typed into the app: where the 003 server is and the key that proves it's you. */
class Prefs(context: Context) {
    private val sp = context.getSharedPreferences("agent003", Context.MODE_PRIVATE)

    var serverUrl: String
        get() = sp.getString("server_url", DEFAULT_SERVER) ?: DEFAULT_SERVER
        set(v) = sp.edit().putString("server_url", v.trim().trimEnd('/')).apply()

    var apiKey: String
        get() = sp.getString("api_key", "") ?: ""
        set(v) = sp.edit().putString("api_key", v.trim()).apply()

    /** Keep listening after a reboot. */
    var enabled: Boolean
        get() = sp.getBoolean("enabled", false)
        set(v) = sp.edit().putBoolean("enabled", v).apply()

    /** After 003 answers, listen a few seconds for a follow-up without needing "003" again. */
    var followUp: Boolean
        get() = sp.getBoolean("follow_up", true)
        set(v) = sp.edit().putBoolean("follow_up", v).apply()

    val configured: Boolean get() = serverUrl.startsWith("http") && apiKey.isNotEmpty()

    companion object {
        const val DEFAULT_SERVER = "https://telegram-bot-sxhj.onrender.com"
    }
}
