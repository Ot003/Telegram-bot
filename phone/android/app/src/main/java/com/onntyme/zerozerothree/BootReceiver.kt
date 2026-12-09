package com.onntyme.zerozerothree

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build

/** Starts listening again after the phone restarts or the app is updated. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (!Prefs(context).enabled) return
        // Android 15 and later won't let an app turn the microphone on at boot by itself:
        // ask for one tap instead.
        if (Build.VERSION.SDK_INT >= 35) {
            WakeService.notifyTapToStart(context)
            return
        }
        try {
            WakeService.start(context)
        } catch (e: Exception) {
            WakeService.notifyTapToStart(context)
        }
    }
}
