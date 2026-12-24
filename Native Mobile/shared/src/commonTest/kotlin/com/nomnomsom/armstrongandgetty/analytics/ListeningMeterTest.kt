package com.nomnomsom.armstrongandgetty.analytics

import com.nomnomsom.armstrongandgetty.testutil.RecordingAnalytics
import kotlin.test.Test
import kotlin.test.assertEquals

class ListeningMeterTest {
    private val analytics = RecordingAnalytics()
    private var now = 1_000_000L
    private val meter = ListeningMeter(analytics, maxGapMs = 2_000, nowMs = { now })

    private val day = "2026-12-23"
    private val otherDay = "2026-12-22"

    private fun assertSent(vararg expected: Pair<String?, Long>) = assertEquals(
        expected.toList<Pair<Any?, Any?>>(),
        analytics.named(AnalyticsEvents.LISTENING_TIME)
            .map { it[AnalyticsEvents.PARAM_DATE] to it[AnalyticsEvents.PARAM_LISTENED_SECONDS] }
    )

    private fun play(ms: Long, date: String? = day) {
        meter.update(isPlaying = true, wantsToPlay = true, episodeDate = date)
        repeat((ms / 500).toInt()) {
            now += 500
            meter.update(isPlaying = true, wantsToPlay = true, episodeDate = date)
        }
    }

    private fun pause(date: String? = day) =
        meter.update(isPlaying = false, wantsToPlay = false, episodeDate = date)

    @Test
    fun pauseSendsTheTimePlayed() {
        play(42_000)
        assertSent()
        pause()
        assertSent(day to 42L)
    }

    @Test
    fun pausedTimeNeverCounts() {
        play(10_000)
        pause()
        repeat(100) {
            now += 500
            pause()
        }
        play(5_000)
        pause()
        assertSent(day to 10L, day to 5L)
    }

    @Test
    fun longListenIsSentEveryFiveMinutesAndAddsUp() {
        play(12 * 60_000)
        pause()
        assertSent(day to 300L, day to 300L, day to 120L)
    }

    @Test
    fun bufferingOrACallNeitherCountsNorSends() {
        play(10_000)
        repeat(20) {
            meter.update(isPlaying = false, wantsToPlay = true, episodeDate = day)
            now += 500
        }
        assertSent()
        play(10_000)
        pause()
        assertSent(day to 20L)
    }

    @Test
    fun switchingEpisodeCreditsEachDay() {
        play(8_000)
        play(3_000, otherDay)
        pause(otherDay)
        assertSent(day to 8L, otherDay to 3L)
    }

    @Test
    fun deletingThePlayingEpisodeStillSendsItsTime() {
        play(8_000)
        pause(date = null)
        assertSent(day to 8L)
    }

    @Test
    fun gapAfterSuspensionOrClockChangeEarnsNothing() {
        play(5_000)
        now += 3_600_000
        play(1_000)
        now -= 3_600_000
        play(1_000)
        pause()
        assertSent(day to 7L)
    }

    @Test
    fun partSecondsCarryOver() {
        play(1_500)
        pause()
        play(1_500)
        pause()
        assertSent(day to 1L, day to 2L)
    }

    @Test
    fun unknownEpisodeIsSentWithoutADate() {
        play(4_000, date = null)
        meter.flush()
        assertEquals(
            listOf(mapOf<String, Any>(AnalyticsEvents.PARAM_LISTENED_SECONDS to 4L)),
            analytics.named(AnalyticsEvents.LISTENING_TIME)
        )
    }
}
