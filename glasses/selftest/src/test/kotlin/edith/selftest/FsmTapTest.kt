package edith.selftest

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import edith.platform.RawTouch
import edith.selftest.tests.FsmTap
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * R2-9: the T6/T7 replay classifies like the HUD on the same device, `slide_axes=auto` included: on
 * the X3 (rayneo flavor, X-only temple pad) raw vertical slides are not the HUD's, so they are not
 * counted under `slop_<px>`; `xy_slop_<hud px>` shows what `slide_axes=xy` would make of them.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31])
class FsmTapTest {
    private val ctx: Context = ApplicationProvider.getApplicationContext()

    private fun verticalSlide(t0: Long) = listOf("ACTION_DOWN" to 100f, "ACTION_MOVE" to 160f, "ACTION_MOVE" to 230f, "ACTION_UP" to 260f)
        .mapIndexed { i, (a, y) -> RawTouch(t0 + 40L * i, t0 + 40L * i, a, 1, 300f, y, 1, 0, "test") }

    private fun slides(counts: Map<String, Int>) = counts.filterKeys { it == "slide_up" || it == "slide_down" }.values.sum()

    @Test fun replayFollowsTheHudsSlideAxesOnThisFlavor() {
        val tap = FsmTap(ctx)
        verticalSlide(1_000).forEach(tap::add)
        val r = tap.take()
        val xOnly = BuildConfig.FLAVOR == "rayneo"
        for (s in tap.slops) assertEquals("slop $s", if (xOnly) 0 else 1, slides(r.getValue("slop_${s.toInt()}")))
        assertEquals(1, slides(r.getValue("xy_slop_${tap.hudSlop.toInt()}")))
        assertEquals(if (xOnly) "x" else "xy", tap.config()["slide_axes_auto"])
    }

    @Test fun anXOnlyPadDropsRawVerticalSlides() {
        for (xOnly in listOf(true, false)) {
            val tap = FsmTap(ctx, xOnlyPad = xOnly)
            verticalSlide(1_000).forEach(tap::add)
            assertEquals(if (xOnly) 0 else 1, slides(tap.take().getValue("slop_${tap.hudSlop.toInt()}")))
        }
        assertTrue(FsmTap(ctx, xOnlyPad = true).take().values.all { it.isEmpty() })   // take() forgets
    }
}
