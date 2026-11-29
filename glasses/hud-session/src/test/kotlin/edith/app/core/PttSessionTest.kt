package edith.app.core

import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.long
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * PTT pre-roll through the whole session (C46; interfaces §2–§3): frames from DOWN−0 ms are in
 * `audio.up`, `preroll: true` frames come first and in capture order, then live frames; an early
 * UP uploads nothing and releases the mic.
 */
class PttSessionTest {
    private val clock = Clock(10_000)
    private val mic = FakeMic()
    private val tr = FakeTransport()

    /** Mic frames every 20 ms in [from, to). */
    private fun HudSession.frames(from: Long, to: Long) { var t = from; while (t < to) { pipe.onFrame(frameAt(t)); t += 20 } }

    private fun HudSession.tickTo(t: Long) { while (clock.t < t) { clock.t += 20; tick() } }

    @Test fun prerollFromDownIsUploadedFirstInOrder() {
        val s = session(clock = clock, mic = mic, tr = tr)
        s.frames(9_900, 10_000)                                  // mic not armed: dropped
        s.touch(Touch(TouchAction.DOWN, 10_000, 1, 50f, 50f))
        assertTrue(mic.isOpen)
        s.frames(10_000, 10_300)                                 // first frame starts at DOWN−0 ms
        s.tickTo(10_300)
        assertEquals(listOf("ptt_down"), tr.kinds())
        val types = tr.msgs.map { if (it is FakeTransport.Text) it.type else "audio" }
        val iDown = types.indexOf("input.event"); val iStart = types.indexOf("voice.session.start"); val iAudio = types.indexOf("audio")
        assertTrue("ptt_down, then voice.session.start, then audio", iDown < iStart && iStart < iAudio)
        s.frames(10_300, 10_400)                                  // live
        clock.t = 10_500
        s.touch(Touch(TouchAction.UP, 10_500, 1, 50f, 50f))
        val audio = tr.audio()
        val times = audio.map { frameT(it.payload) }
        assertEquals(10_000L, times.first())                     // DOWN−0 ms frame included
        assertEquals((10_000L until 10_400L step 20).toList(), times)   // nothing lost, nothing reordered
        val pre = audio.map { it.header["preroll"]!!.jsonPrimitive.boolean }
        assertEquals(15, pre.count { it })                       // 300 ms of pre-roll
        assertTrue(pre.take(15).all { it } && pre.drop(15).none { it })
        val seqs = audio.map { it.header["seq"]!!.jsonPrimitive.long }
        assertEquals(seqs.sorted(), seqs)
        assertEquals("pcm_s16le", audio[0].header["codec"]!!.jsonPrimitive.content)
        assertEquals(16_000L, audio[0].header["sr"]!!.jsonPrimitive.long)
        // close: voice.session.stop then ptt_up; mic released
        val tail = tr.texts().takeLast(2).map { it.type }
        assertEquals(listOf("voice.session.stop", "input.event"), tail)
        assertEquals("ptt_up", tr.kinds().last())
        assertFalse(mic.isOpen)
        val start = tr.texts("voice.session.start").single().body
        assertEquals("ptt", start["trigger"]!!.jsonPrimitive.content)
        assertEquals(start["session_id"], tr.texts("voice.session.stop").single().body["session_id"])
    }

    @Test fun ringHoldsOnly500msAndNothingBeforeDown() {
        val s = session(clock = clock, mic = mic, tr = tr)
        s.touch(Touch(TouchAction.DOWN, 10_000, 1))
        s.frames(9_960, 10_280)                                   // frames before DOWN (mic already buffering) are cut
        assertEquals(14, s.pipe.ringSize())
        s.pipe.arm(10_000)
        s.frames(10_280, 10_800)
        assertEquals(25, s.pipe.ringSize())                       // 500 ms ring
    }

    @Test fun earlyUpInHoldModeSendsNothingAndReleasesMic() {
        val s = session(clock = clock, mic = mic, tr = tr)
        s.touch(Touch(TouchAction.DOWN, 10_000, 1))
        s.frames(10_000, 10_200)
        s.tickTo(10_200)
        clock.t = 10_250
        s.touch(Touch(TouchAction.UP, 10_250, 1))
        assertTrue(tr.audio().isEmpty())
        assertTrue(tr.texts("voice.session.start").isEmpty())
        assertFalse(tr.kinds().contains("ptt_down"))
        assertFalse(mic.isOpen)
        assertEquals(0, s.pipe.ringSize())
    }

    @Test fun twoPointersNeverStartAVoiceSession() {
        val s = session(clock = clock, mic = mic, tr = tr)
        s.touch(Touch(TouchAction.DOWN, 10_000, 1))
        s.frames(10_000, 10_100)
        s.touch(Touch(TouchAction.POINTER_DOWN, 10_100, 2))
        s.frames(10_100, 11_500)
        s.tickTo(11_500)
        s.touch(Touch(TouchAction.POINTER_UP, 11_400, 2)); s.touch(Touch(TouchAction.UP, 11_450, 1))
        assertFalse(tr.kinds().contains("ptt_down"))
        assertTrue(tr.texts("voice.session.start").isEmpty())
        assertTrue(tr.audio().isEmpty())
        assertFalse(mic.isOpen)
        assertEquals(listOf("two_finger_hold"), tr.kinds())
    }

    @Test fun toggleModeFlushesTheTapRingOnDecision() {
        val s = session(AppConfig(ws = "ws://x", token = "t", ptt = PttMode.TOGGLE), clock, mic, tr)
        s.touch(Touch(TouchAction.DOWN, 10_000, 1))
        s.frames(10_000, 10_100)
        clock.t = 10_100
        s.touch(Touch(TouchAction.UP, 10_100, 1))
        assertTrue(mic.isOpen)                                    // ring kept through the 450 ms decision
        s.frames(10_100, 10_540)
        s.tickTo(10_560)
        assertEquals(listOf("tap", "ptt_down"), tr.kinds())
        assertEquals(10_000L, frameT(tr.audio().first().payload))   // still from the tap's DOWN
        assertTrue(tr.audio().all { it.header["preroll"]!!.jsonPrimitive.boolean })
    }

    @Test fun btPttStreamsWithTriggerBtPtt() {
        val s = session(clock = clock, mic = mic, tr = tr)
        s.key(true, 85, 0, 10_000)
        s.frames(10_000, 10_100)
        s.key(false, 85, 0, 10_000)
        assertEquals(listOf("bt_ptt_down", "bt_ptt_up"), tr.kinds())
        assertEquals("bt_ptt", tr.texts("voice.session.start").single().body["trigger"]!!.jsonPrimitive.content)
        assertEquals(5, tr.audio().size)
        assertFalse(mic.isOpen)
    }

    /** GLS-2: a cancelled press says why in voice.session.stop and drops the buffered audio. */
    @Test fun cancelledPressStopsWithReasonAndDropsBufferedAudio() {
        val s = session(clock = clock, mic = mic, tr = tr)
        s.touch(Touch(TouchAction.DOWN, 10_000, 1))
        s.frames(10_000, 10_300)
        s.tickTo(10_300)
        val sent = tr.audio().size
        s.pipe.onFrame(frameAt(10_300))                           // one more live frame in flight
        s.touch(Touch(TouchAction.POINTER_DOWN, 10_320, 2))       // second finger: abort
        assertEquals("second_pointer", tr.texts("voice.session.stop").single().body["reason"]!!.jsonPrimitive.content)
        s.pipe.onFrame(frameAt(10_340))                           // after the abort nothing more goes up
        assertEquals(sent + 1, tr.audio().size)
        assertEquals(0, s.pipe.ringSize())
        assertFalse(mic.isOpen)
        assertFalse(InputFsm.submits("second_pointer"))
    }

    /** GLS-3: a hold past 8 s is closed (reason cap) and the mic released. */
    @Test fun holdPttIsCappedAndTheMicReleased() {
        val s = session(clock = clock, mic = mic, tr = tr)
        s.touch(Touch(TouchAction.DOWN, 10_000, 1)); s.tickTo(10_300)
        s.tickTo(18_300)
        assertEquals("cap", tr.texts("voice.session.stop").single().body["reason"]!!.jsonPrimitive.content)
        assertFalse(mic.isOpen)
        assertEquals(listOf("ptt_down", "ptt_up"), tr.kinds())
    }

    /** GLS-4: a mic that failed to open shows MIC ERR and never starts a voice session. */
    @Test fun micFailureSuppressesTheVoiceSessionAndShows() {
        mic.failOpen = "RECORD_AUDIO not granted"
        val s = session(clock = clock, mic = mic, tr = tr)
        s.touch(Touch(TouchAction.DOWN, 10_000, 1)); s.tickTo(10_400)
        assertTrue(tr.texts("voice.session.start").isEmpty())
        assertEquals("RECORD_AUDIO not granted", s.live(clock.t, null, null).micError)
        s.touch(Touch(TouchAction.UP, 10_500, 1))
        assertTrue(tr.texts("voice.session.stop").isEmpty())
    }

    /** GLS-15: losing the link closes the press and releases the mic (on the next tick, UI thread). */
    @Test fun linkLossResetsInputAndVoice() {
        val s = session(clock = clock, mic = mic, tr = tr)
        s.touch(Touch(TouchAction.DOWN, 10_000, 1)); s.tickTo(10_300)
        assertTrue(s.fsm.pttOpen && mic.isOpen)
        tr.connected = false
        s.onClosed(1006, "EOFException")
        assertTrue(s.fsm.pttOpen)                                 // nothing touched off the UI thread
        s.tickTo(10_320)
        assertFalse(s.fsm.pttOpen)
        assertFalse(mic.isOpen)
        assertNull(s.voiceSessionId)
    }

    @Test fun pauseReleasesMicAndClosesSession() {
        val s = session(clock = clock, mic = mic, tr = tr)
        s.touch(Touch(TouchAction.DOWN, 10_000, 1)); s.tickTo(10_320)
        assertTrue(mic.isOpen)
        s.pause()
        assertFalse(mic.isOpen)
        assertEquals("ptt_up", tr.kinds().last())
        assertEquals("pause", tr.texts("voice.session.stop").single().body["reason"]!!.jsonPrimitive.content)
    }
}
