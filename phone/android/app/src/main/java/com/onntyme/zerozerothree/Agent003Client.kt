package com.onntyme.zerozerothree

import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.SocketTimeoutException
import java.net.URL

/** Sends what you said to the 003 server (POST /api/003) and returns 003's spoken answer. Blocking: call off the main thread. */
class Agent003Client(private val prefs: Prefs) {

    class Failure(message: String) : Exception(message)

    fun ask(text: String): String {
        if (!prefs.configured) throw Failure("I'm not set up yet. Open the 003 app and enter the server address and key.")
        val conn = URL("${prefs.serverUrl}/api/003").openConnection() as HttpURLConnection
        try {
            conn.requestMethod = "POST"
            conn.connectTimeout = 60_000   // a sleeping free server can take ~50 s to wake up
            conn.readTimeout = 180_000     // web research can take a while
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            conn.setRequestProperty("Authorization", "Bearer ${prefs.apiKey}")
            val body = JSONObject().put("text", text).put("device", "Android phone").toString()
            conn.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }

            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val raw = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() } ?: ""
            return when (code) {
                200 -> JSONObject(raw).optString("reply").ifBlank { "Done." }
                401 -> throw Failure("The key in the app doesn't match the server's PHONE_API_KEY.")
                503 -> throw Failure("The server's phone access is off. Set PHONE_API_KEY on the server.")
                404 -> throw Failure("The server doesn't have the 003 phone endpoint yet. Redeploy it.")
                else -> throw Failure("The server had a problem, error $code.")
            }
        } catch (e: SocketTimeoutException) {
            throw Failure("The server took too long to answer.")
        } catch (e: IOException) {
            throw Failure("I can't reach the server. Check your internet connection.")
        } finally {
            conn.disconnect()
        }
    }
}
