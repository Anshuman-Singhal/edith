package edith.selftest.tests

import android.content.Context
import android.view.ViewConfiguration
import edith.selftest.BuildConfig
import edith.app.core.FsmConfig
import edith.app.core.FsmReplay
import edith.app.core.Touch
import edith.platform.RawTouch

/**
 * GLS-11: T6/T7 also replay their raw touches through the HUD's own InputFsm (:input-fsm), so
 * session 1 shows what the HUD would have classified, not only the vendor classifier. Replayed
 * per prompt for a few slops (system, the SDK's 15 px tap/slide threshold, 30, 50) at the HUD's
 * hold 300 ms / tap gap 300 ms and `slide_axes=auto`, like the HUD on the same device: on the X3
 * (rayneo flavor, X-only temple pad) raw vertical slides are not counted, because the HUD takes
 * slide_up/down from the vendor classifier (R2-9). results.json gets `{"slop_<px>": {"<input kind>":
 * count}, "xy_slop_<hud px>": …}`, the second being what `slide_axes=xy` would classify.
 */
class FsmTap(ctx: Context, private val xOnlyPad: Boolean = BuildConfig.FLAVOR == "rayneo") {
    val systemSlop = ViewConfiguration.get(ctx).scaledTouchSlop.toFloat()
    /** The HUD's default on the X3: max(system slop, SDK IGNORE_DELTA 15 px). */
    val hudSlop = maxOf(systemSlop, 15f)
    val slops = listOf(systemSlop, hudSlop, 30f, 50f).distinct().sorted()
    private val touches = mutableListOf<Touch>()

    fun add(e: RawTouch) { FsmReplay.action(e.action)?.let { touches += Touch(it, e.eventTimeMs, e.pointerCount, e.x, e.y) } }

    /** Classifies what was added since the last call, then forgets it. */
    private fun cfg(slop: Float, axes: String) = FsmConfig(slopPx = slop, rawVerticalSlides = FsmConfig.rawVertical(axes, xOnlyPad))

    fun take(): Map<String, Map<String, Int>> =
        (slops.associate { "slop_${it.toInt()}" to FsmReplay.counts(touches, cfg(it, "auto")) } +
            ("xy_slop_${hudSlop.toInt()}" to FsmReplay.counts(touches, cfg(hudSlop, "xy")))).also { touches.clear() }

    fun config(): Map<String, Any?> = mapOf("slops_px" to slops.map { it.toInt() }, "hud_default_slop_px" to hudSlop.toInt(),
        "hold_ms" to FsmConfig().holdMs, "tap_gap_ms" to FsmConfig().tapGapMs,
        "slide_axes_auto" to if (FsmConfig.rawVertical("auto", xOnlyPad)) "xy" else "x")
}
