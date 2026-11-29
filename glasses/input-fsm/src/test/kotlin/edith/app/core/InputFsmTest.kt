package edith.app.core

import edith.hud.InputCtx
import edith.hud.InputKind
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** InputFsm timing tables (hud.md §7; C46, C47, C101, C106, C109). Times are raw event ms. */
class InputFsmTest {
    private var screen = InputCtx(proposal_id = "p-1", alert_id = "al-1")
    private fun fsm(c: FsmConfig = FsmConfig()) = InputFsm(c) { screen }

    private fun inputs(outs: List<Out>) = outs.filterIsInstance<Out.Input>().map { it.event }
    private fun kinds(outs: List<Out>) = inputs(outs).map { it.kind }

    /** Drives a script of touches with 20 ms ticks between them; returns every output in order. */
    private fun run(f: InputFsm, vararg ev: Touch): List<Out> {
        val out = mutableListOf<Out>()
        var t = ev.first().tMs
        for (e in ev) {
            while (t + 20 < e.tMs) { t += 20; out += f.onTick(t) }
            out += f.onTouch(e); t = e.tMs
        }
        return out
    }

    private fun down(t: Long, x: Float = 100f, y: Float = 100f) = Touch(TouchAction.DOWN, t, 1, x, y)
    private fun up(t: Long, x: Float = 100f, y: Float = 100f) = Touch(TouchAction.UP, t, 1, x, y)
    private fun move(t: Long, x: Float, y: Float = 100f, n: Int = 1) = Touch(TouchAction.MOVE, t, n, x, y)

    @Test fun holdOpensPttAt300msWithHeldMsAndCtxFromFirstDown() {
        val f = fsm()
        val a = f.onTouch(down(1000))
        assertTrue(a.single() is Out.MicArm)                       // mic opens on DOWN (pre-roll)
        assertTrue(f.onTick(1280).isEmpty())
        screen = InputCtx(proposal_id = "p-2")                     // screen changed after DOWN
        val b = f.onTick(1300)
        val ev = inputs(b).single()
        assertEquals(InputKind.ptt_down, ev.kind)
        assertEquals(300L, ev.held_ms)
        assertEquals("p-1", ev.ctx?.proposal_id)                   // ctx captured at the first DOWN (C101)
        assertEquals(Out.PttOpen("ptt"), b.last())
        val c = f.onTouch(up(2000))
        assertEquals(Out.PttClose("ptt", "up"), c.first())
        assertEquals(listOf(InputKind.ptt_up), kinds(c))
    }

    @Test fun earlyUpInHoldModeSendsNoPttAndReleasesMic() {
        for (dur in listOf(50L, 150L, 299L)) {
            val f = fsm()
            val out = run(f, down(1000), up(1000 + dur))
            assertFalse(kinds(out).contains(InputKind.ptt_down))
            assertTrue(out.none { it is Out.PttOpen })
            assertTrue("UP after $dur ms releases the mic", out.contains(Out.MicRelease))
            assertEquals(listOf(InputKind.tap), kinds(out))          // a tap, harmless by default
        }
    }

    @Test fun slide400msIsASlideNeverPtt() {
        val f = fsm()
        val out = run(f, down(1000, 100f), move(1060, 104f), move(1120, 120f), move(1250, 200f), move(1350, 300f), up(1400, 320f))
        assertEquals(listOf(InputKind.slide_fwd), kinds(out))
        assertTrue(out.none { it is Out.PttOpen })
        assertEquals(1, out.count { it == Out.MicRelease })
        val down = run(fsm(), down(9000, 100f, 100f), move(9100, 100f, 200f), up(9400, 100f, 260f))
        assertEquals(listOf(InputKind.slide_down), kinds(down))
    }

    @Test fun naturalModeInvertsFwdBack() {
        val normal = run(fsm(), down(1000, 300f), move(1100, 200f), up(1400, 100f))
        val inverted = run(fsm(FsmConfig(slideInvertX = true)), down(1000, 300f), move(1100, 200f), up(1400, 100f))
        assertEquals(listOf(InputKind.slide_back), kinds(normal))
        assertEquals(listOf(InputKind.slide_fwd), kinds(inverted))
    }

    @Test fun movementWithinSlopForTheFirst300msStillOpensPtt() {
        val f = fsm(FsmConfig(slopPx = 8f))
        val out = run(f, down(1000, 100f), move(1100, 105f), move(1200, 103f), move(1320, 106f))
        assertEquals(listOf(InputKind.ptt_down), kinds(out))
        // once PTT is open, later movement does not end it
        assertTrue(kinds(f.onTouch(move(1500, 200f))).isEmpty())
        assertEquals(listOf(InputKind.ptt_up), kinds(f.onTouch(up(1800, 200f))))
    }

    @Test fun tapsWithin300msShareGestureSeqSlowerTapStartsNewOne() {
        val f = fsm()
        val a = run(f, down(1000), up(1060), down(1300), up(1360))      // gap 240 ms
        val ev = inputs(a)
        assertEquals(listOf(InputKind.tap, InputKind.double_tap), ev.map { it.kind })
        assertEquals(ev[0].gesture_seq, ev[1].gesture_seq)            // double-tap carries the sequence's gesture_seq
        val b = run(f, down(1661), up(1720))                         // 301 ms after the previous UP
        val e2 = inputs(b).single()
        assertEquals(InputKind.tap, e2.kind)
        assertTrue(e2.gesture_seq > ev[1].gesture_seq)
        val c = run(f, down(2020), up(2080))                         // exactly 300 ms → same sequence
        assertEquals(InputKind.double_tap, inputs(c).single().kind)
        assertEquals(e2.gesture_seq, inputs(c).single().gesture_seq)
    }

    @Test fun slowTripleTapIsNeverSplitAndTripleEmitsAtOnce() {
        val f = fsm()
        val out = run(f, down(1000), up(1050), down(1300), up(1350), down(1600), up(1650))
        val ev = inputs(out)
        assertEquals(listOf(InputKind.tap, InputKind.double_tap, InputKind.triple_tap), ev.map { it.kind })
        assertEquals(1, ev.map { it.gesture_seq }.toSet().size)
        // triple_tap is emitted on the third UP itself, with no decision window afterwards
        assertEquals(InputKind.triple_tap, inputs(out.takeLast(3)).last().kind)
        assertTrue(f.onTick(1660).isEmpty() && f.onTick(2500).isEmpty())
        // a 4th quick tap starts a new sequence (STOP already sent)
        val fourth = inputs(run(f, down(1700), up(1750))).single()
        assertEquals(InputKind.tap, fourth.kind)
        assertTrue(fourth.gesture_seq > ev[2].gesture_seq)
    }

    @Test fun secondPointerBeforePttCancelsAndNeverOpensVoice() {
        val f = fsm()
        val out = run(f, down(1000), Touch(TouchAction.POINTER_DOWN, 1100, 2), move(1200, 100f, n = 2),
            move(1500, 100f, n = 2), Touch(TouchAction.POINTER_UP, 1700, 2), up(1750))
        assertFalse(kinds(out).contains(InputKind.ptt_down))
        assertTrue(out.none { it is Out.PttOpen })
        assertTrue(out.contains(Out.MicRelease))
        val two = inputs(out).single()
        assertEquals(InputKind.two_finger_hold, two.kind)
        assertEquals(600L, two.duration_ms)                             // POINTER_DOWN 1100 → POINTER_UP 1700
        assertEquals(2, two.pointer_count)
        assertEquals("p-1", two.ctx?.proposal_id)
    }

    @Test fun twoFingerDurationComesFromRawEventTimesNotTicks() {
        val f = fsm()
        val out = mutableListOf<Out>()
        out += f.onTouch(Touch(TouchAction.DOWN, 5000, 1))
        out += f.onTouch(Touch(TouchAction.POINTER_DOWN, 5010, 2))
        out += f.onTick(9999)                                          // late, irregular ticks do not matter
        out += f.onTouch(Touch(TouchAction.POINTER_UP, 6234, 2))
        out += f.onTouch(Touch(TouchAction.UP, 6300, 1))
        assertEquals(1224L, inputs(out).single().duration_ms)
        assertFalse(kinds(out).contains(InputKind.ptt_down))
        assertNull(f.holdProgress(7000))
    }

    @Test fun holdProgressRingTracksTwoFingerHold() {
        val f = fsm()
        f.onTouch(Touch(TouchAction.DOWN, 0, 1)); f.onTouch(Touch(TouchAction.POINTER_DOWN, 20, 2))
        assertEquals(0.5f, f.holdProgress(520)!!, 1e-3f)
        assertEquals(1f, f.holdProgress(3000)!!, 1e-3f)
    }

    @Test fun secondPointerAfterPttOpenClosesTheSession() {
        val f = fsm()
        val out = run(f, down(1000), Touch(TouchAction.MOVE, 1400, 1, 100f, 100f), Touch(TouchAction.POINTER_DOWN, 1500, 2))
        assertEquals(listOf(InputKind.ptt_down, InputKind.ptt_up), kinds(out))
        assertTrue(out.contains(Out.PttClose("ptt", "second_pointer")))
        // GLS-6: the second finger held ≥1 s and released is still no two_finger_hold (voice gesture, never a confirm)
        val rest = run(f, Touch(TouchAction.MOVE, 1600, 2), Touch(TouchAction.POINTER_UP, 2800, 2), up(2900))
        assertTrue(kinds(rest).isEmpty())
        assertFalse(InputFsm.submits("second_pointer"))
    }

    @Test fun toggleModeKeepsRingThroughTheTapDecision() {
        val f = fsm(FsmConfig(pttMode = PttMode.TOGGLE))
        val a = run(f, down(1000), up(1080))
        assertEquals(listOf(InputKind.tap), kinds(a))
        assertFalse("ring kept: no release on the tap", a.contains(Out.MicRelease))
        assertTrue(f.onTick(1500).isEmpty())                            // 420 ms after UP: still deciding
        val b = f.onTick(1530)                                          // 450 ms after UP: confirmed single tap
        assertEquals(InputKind.ptt_down, inputs(b).single().kind)
        assertEquals(530L, inputs(b).single().held_ms)                  // DOWN → emit
        assertEquals(Out.PttOpen("ptt"), b.last())
        val c = run(f, down(3000), up(3050))                            // next tap toggles off
        assertTrue(kinds(c).contains(InputKind.ptt_up))
        // a double-tap inside the decision window never opens PTT
        val g = fsm(FsmConfig(pttMode = PttMode.TOGGLE))
        val d = run(g, down(1000), up(1050), down(1250), up(1300)) + g.onTick(2000)
        assertEquals(listOf(InputKind.tap, InputKind.double_tap), kinds(d))
        assertTrue(d.contains(Out.MicRelease))
        // 8 s cap
        val h = fsm(FsmConfig(pttMode = PttMode.TOGGLE))
        run(h, down(0), up(50)); h.onTick(500)
        assertTrue(h.onTick(8400).isEmpty())
        assertEquals(listOf(InputKind.ptt_up), kinds(h.onTick(8500)))
    }

    @Test fun btKeyDownOpensSessionWithHeldMsUpCloses() {
        val f = fsm()
        val a = f.onKey(true, 79, 0, downTimeMs = 1000, nowMs = 1004)
        assertTrue(a.first() is Out.MicArm)
        val ev = inputs(a).single()
        assertEquals(InputKind.bt_ptt_down, ev.kind)
        assertEquals(4L, ev.held_ms)
        assertEquals("p-1", ev.ctx?.proposal_id)
        assertEquals(Out.PttOpen("bt_ptt"), a.last())
        assertTrue(f.onKey(true, 79, 1, 1000, 1500).isEmpty())          // auto-repeat ignored
        assertTrue(f.onKey(true, 30, 0, 1000, 1500).isEmpty())          // not a PTT key
        assertEquals(listOf(InputKind.bt_ptt_up), kinds(f.onKey(false, 79, 0, 1000, 2000)))
    }

    @Test fun sdkModeOnlyTimesPttAndSlideCancelsIt() {
        val f = fsm(FsmConfig(classifyTaps = false))
        val a = run(f, down(1000), up(1100))
        assertTrue(kinds(a).isEmpty())                                  // taps come from the vendor classifier
        val b = f.onClassified(InputKind.tap, 1100) + f.onClassified(InputKind.double_tap, 1300)
        assertEquals(inputs(b)[0].gesture_seq, inputs(b)[1].gesture_seq)
        run(f, down(2000)); val open = f.onTick(2300)
        assertEquals(listOf(InputKind.ptt_down), kinds(open))
        val s = f.onClassified(InputKind.slide_fwd, 2400)
        assertEquals(listOf(InputKind.ptt_up, InputKind.slide_fwd), kinds(s))
    }

    /** GLS-2/GLS-5: a tick that runs before a queued UP (main-thread stall) must not turn a tap into a voice press. */
    @Test fun lateTickBeforeQueuedUpAbortsPttAndKeepsTheTap() {
        val f = fsm()
        f.onTouch(down(1000))
        assertEquals(listOf(InputKind.ptt_down), kinds(f.onTick(1350)))          // the stall: wall time passed 300 ms
        val u = f.onTouch(up(1100))                                            // the UP's own time: a 100 ms tap
        assertEquals(Out.PttClose("ptt", "early_up"), u.first())
        assertEquals(listOf(InputKind.ptt_up, InputKind.tap), kinds(u))
        assertFalse(InputFsm.submits("early_up"))
        // a promoted third tap still emits the STOP
        val g = fsm()
        val a = run(g, down(1000), up(1050), down(1200), up(1250), down(1400))
        g.onTick(1800)
        val third = g.onTouch(up(1450))
        assertEquals(InputKind.triple_tap, kinds(third).last())
        assertEquals(listOf(InputKind.tap, InputKind.double_tap), kinds(a))
    }

    /** GLS-2: only an ordinary end of press submits the utterance; every cancel path aborts. */
    @Test fun stopReasonsSubmitOnlyOnOrdinaryEnds() {
        for (r in listOf("up", "key_up", "cap")) assertTrue(r, InputFsm.submits(r))
        for (r in listOf("second_pointer", "slide", "cancel", "redown", "wear", "pause", "link", "early_up", "key_lost")) assertFalse(r, InputFsm.submits(r))
        val t = fsm(FsmConfig(pttMode = PttMode.TOGGLE))
        run(t, down(0), up(50)); t.onTick(500)
        assertTrue(run(t, down(3000), up(3050)).contains(Out.PttClose("ptt", "up")))   // toggle off = end of press
        val c = fsm(); run(c, down(0)); c.onTick(300)
        assertEquals(Out.PttClose("ptt", "cancel"), c.onTouch(Touch(TouchAction.CANCEL, 400, 1)).first())
    }

    /** GLS-3: hold PTT has the same 8 s cap as the toggle; the rest of the press is dead. */
    @Test fun holdPttIsCapped() {
        val f = fsm()
        run(f, down(0)); assertEquals(listOf(InputKind.ptt_down), kinds(f.onTick(300)))
        assertTrue(f.onTick(8299).isEmpty())
        val cap = f.onTick(8300)
        assertEquals(listOf(Out.PttClose("ptt", "cap")), cap.filterIsInstance<Out.PttClose>())
        assertEquals(listOf(InputKind.ptt_up), kinds(cap))
        assertFalse(f.pttOpen)
        assertTrue(kinds(f.onTouch(up(9000))).isEmpty())
        assertEquals(listOf(InputKind.tap), kinds(run(f, down(9500), up(9550))))
    }

    /** GLS-3: a lost BT key-up is capped, and a later press (or a re-press after >1 s) works. */
    @Test fun btUpLostIsCappedAndNextPressWorks() {
        val f = fsm()
        f.onKey(true, 79, 0, downTimeMs = 1000, nowMs = 1000)
        assertTrue(f.onTick(8999).isEmpty())
        val cap = f.onTick(9000)
        assertTrue(cap.contains(Out.PttClose("bt_ptt", "cap")))
        assertEquals(listOf(InputKind.bt_ptt_up), kinds(cap))
        assertFalse(f.pttOpen)
        assertTrue(f.onTouch(down(9500)).contains(Out.MicArm(9500)))       // touch PTT is no longer locked out
        f.onTouch(up(9550))
        assertEquals(InputKind.bt_ptt_down, kinds(f.onKey(true, 79, 0, 10_000, 10_000)).single())
        // the key-up of that press is lost too; a fresh DOWN 1.5 s later replaces the stale session
        val re = f.onKey(true, 79, 0, 11_500, 11_500)
        assertEquals(Out.PttClose("bt_ptt", "key_lost"), re.first())
        assertEquals(listOf(InputKind.bt_ptt_up, InputKind.bt_ptt_down), kinds(re))
        assertTrue(f.onKey(true, 79, 0, 11_900, 11_900).isEmpty())          // a bounce within 1 s is ignored
    }

    /** GLS-5: STOP (and every input) is sent before the mic is released. */
    @Test fun tripleTapEmitsStopBeforeMicRelease() {
        val out = run(fsm(), down(1000), up(1050), down(1200), up(1250), down(1400), up(1450))
        for (k in listOf(InputKind.tap, InputKind.double_tap, InputKind.triple_tap)) {
            val i = out.indexOfFirst { it is Out.Input && it.event.kind == k }
            val rel = out.withIndex().firstOrNull { it.index > i && it.value == Out.MicRelease }?.index
            assertTrue("$k before its MicRelease: $out", rel != null && i < rel)
        }
    }

    /** GLS-10: on an X-only temple pad vertical slides come from the vendor classifier, never from raw y. */
    @Test fun rawVerticalSlidesCanBeLeftToTheVendor() {
        val f = fsm(FsmConfig(rawVerticalSlides = false))
        val out = run(f, down(9000, 100f, 100f), move(9100, 100f, 200f), up(9400, 100f, 260f))
        assertTrue(kinds(out).isEmpty())
        assertTrue(out.contains(Out.MicRelease))
        assertEquals(listOf(InputKind.slide_fwd), kinds(run(f, down(10_000, 100f), move(10_100, 200f), up(10_400, 300f))))
    }

    @Test fun resetOnPauseClosesEverything() {
        val f = fsm()
        run(f, down(1000)); f.onTick(1300)
        val r = f.reset("pause")
        assertTrue(r.contains(Out.PttClose("ptt", "pause")))
        assertTrue(r.contains(Out.MicRelease))
        assertFalse(f.pttOpen)
    }
}
