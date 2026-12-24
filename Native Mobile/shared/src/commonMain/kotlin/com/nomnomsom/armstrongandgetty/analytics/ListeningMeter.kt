package com.nomnomsom.armstrongandgetty.analytics

import com.nomnomsom.armstrongandgetty.util.AppLog

/**
 * Turns player updates into `listening_time` events: how long audio really played, wherever it
 * was started from (app, lock screen, Android Auto, Cast). Real time, not audio time: an hour
 * of the show at 2x is 30 minutes.
 *
 * Fed by exactly one source per platform, or time counts twice: Android's `PlaybackService`
 * (it outlives the UI), iOS's `startListeningMeter`. Not thread-safe; main thread only.
 *
 * Errs toward counting too little: a gap over [maxGapMs] between updates earns nothing, and
 * time not yet sent (up to [FLUSH_MS]) is lost if the process is killed mid-play.
 */
class ListeningMeter(
    private val analytics: AnalyticsTracker,
    private val maxGapMs: Long,
    private val nowMs: () -> Long,
) {
    private var lastUpdateMs = 0L
    private var wasPlaying = false
    private var episodeDate: String? = null
    private var pendingMs = 0L

    /**
     * Call on every player change and regularly while playing. [wantsToPlay] stays true while
     * audio is only held back (buffering after a seek, a call), so those don't send an event.
     */
    fun update(isPlaying: Boolean, wantsToPlay: Boolean, episodeDate: String?) {
        val now = nowMs()
        val gap = now - lastUpdateMs
        if (wasPlaying && gap in 1..maxGapMs) pendingMs += gap
        lastUpdateMs = now
        wasPlaying = isPlaying

        if (episodeDate != this.episodeDate) {
            flush()
            pendingMs = 0L
            this.episodeDate = episodeDate
        }
        if (!wantsToPlay || pendingMs >= FLUSH_MS) flush()
    }

    /** Sends whole seconds not yet sent; the rest of a second stays for the next event. */
    fun flush() {
        val seconds = pendingMs / 1_000
        if (seconds == 0L) return
        pendingMs -= seconds * 1_000
        val params = mutableMapOf<String, Any>(AnalyticsEvents.PARAM_LISTENED_SECONDS to seconds)
        episodeDate?.let { params[AnalyticsEvents.PARAM_DATE] = it }
        AppLog.d(TAG, "listened ${seconds}s to $episodeDate")
        analytics.logEvent(AnalyticsEvents.LISTENING_TIME, params)
    }

    companion object {
        private const val TAG = "ListeningMeter"

        /** Longest stretch of listening held before it is sent. */
        const val FLUSH_MS = 5 * 60_000L
    }
}
