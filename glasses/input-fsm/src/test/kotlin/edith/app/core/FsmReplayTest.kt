package edith.app.core

import edith.hud.InputKind
import org.junit.Assert.assertEquals
import org.junit.Test

/** GLS-11/GLS-13: T6/T7 raw logs replayed through the HUD's InputFsm. */
class FsmReplayTest {
    private fun line(a: String, et: Long, n: Int = 1, x: Float = 100f, y: Float = 100f) =
        mapOf("k" to "touch", "a" to a, "et" to et, "n" to n, "x" to x, "y" to y)

    @Test fun actionStringsFromActionToStringIncludingPointerIndex() {
        assertEquals(TouchAction.POINTER_DOWN, FsmReplay.action("ACTION_POINTER_DOWN(0)"))
        assertEquals(TouchAction.POINTER_UP, FsmReplay.action("ACTION_POINTER_UP(1)"))
        assertEquals(TouchAction.DOWN, FsmReplay.action("ACTION_DOWN"))
        assertEquals(null, FsmReplay.action("ACTION_HOVER_MOVE"))
    }

    @Test fun replayClassifiesHoldsTapsTwoFingerAndSlides() {
        val log = listOf(
            line("ACTION_DOWN", 1000), line("ACTION_UP", 1060),                                     // tap
            line("ACTION_DOWN", 2000), line("ACTION_MOVE", 2200, x = 104f), line("ACTION_UP", 2900, x = 104f),  // hold → PTT
            line("ACTION_DOWN", 4000), line("ACTION_POINTER_DOWN(0)", 4050, 2), line("ACTION_POINTER_UP(0)", 5200, 2), line("ACTION_UP", 5210),
            line("ACTION_DOWN", 7000), line("ACTION_MOVE", 7100, x = 160f), line("ACTION_UP", 7300, x = 220f),
            mapOf("k" to "gesture", "g" to "tap"),                                                   // not a touch: ignored
        )
        val touches = log.mapNotNull(FsmReplay::touch)
        assertEquals(12, touches.size)
        assertEquals(listOf(InputKind.tap, InputKind.ptt_down, InputKind.ptt_up, InputKind.two_finger_hold, InputKind.slide_fwd),
            FsmReplay.classify(touches, FsmConfig()))
        // with a 30 px slop the 60 px slide is still a slide, a 4 px wobble is still a hold
        assertEquals(mapOf("tap" to 1, "ptt_down" to 1, "ptt_up" to 1, "two_finger_hold" to 1, "slide_fwd" to 1),
            FsmReplay.counts(touches, FsmConfig(slopPx = 30f)))
        // with a 2 px slop the wobble turns the hold into a slide: what T6 tuning is for
        assertEquals(InputKind.slide_fwd, FsmReplay.classify(touches.subList(2, 5), FsmConfig(slopPx = 2f)).single())
    }
}
