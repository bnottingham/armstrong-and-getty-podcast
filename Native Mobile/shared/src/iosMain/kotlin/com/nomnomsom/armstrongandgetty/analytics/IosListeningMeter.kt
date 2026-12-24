package com.nomnomsom.armstrongandgetty.analytics

import com.nomnomsom.armstrongandgetty.media.PlaybackController
import com.nomnomsom.armstrongandgetty.util.AppLog
import com.nomnomsom.armstrongandgetty.util.nowMs
import kotlinx.coroutines.CoroutineExceptionHandler
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import org.koin.mp.KoinPlatform

private const val TAG = "ListeningMeter"

/** The controller updates twice a second; a longer gap means iOS had suspended the app. */
private const val MAX_GAP_MS = 2_000L

private var started = false

/**
 * Measures listening for the life of the process. iOS keeps the app running while it plays, so
 * the controller's updates also cover lock-screen and car listening. Main
 * thread, after Koin has started. Idempotent.
 */
fun startListeningMeter() {
    if (started) return
    started = true
    val failures = CoroutineExceptionHandler { _, e -> AppLog.w(TAG, "listening meter failed", e) }
    CoroutineScope(SupervisorJob() + Dispatchers.Main + failures).launch {
        val koin = KoinPlatform.getKoin()
        val meter = ListeningMeter(koin.get(), MAX_GAP_MS, ::nowMs)
        koin.get<PlaybackController>().playbackState.collect {
            meter.update(it.isPlaying, it.intendsToPlay, it.currentDayDate)
        }
    }
}
