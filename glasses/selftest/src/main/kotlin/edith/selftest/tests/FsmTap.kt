package edith.selftest.tests

import android.content.Context
import android.view.ViewConfiguration
import edith.app.core.FsmConfig
import edith.app.core.FsmReplay
import edith.app.core.Touch
import edith.platform.RawTouch

/**
 * GLS-11: T6/T7 also replay their raw touches through the HUD's own InputFsm (:input-fsm), so
 * session 1 shows what the HUD would have classified, not only the vendor classifier. Replayed
 * per prompt for a few slops (system, the SDK's 15 px tap/slide threshold, 30, 50) at the HUD's
 * hold 300 ms / tap gap 300 ms; results.json gets `{"slop_<px>": {"<input kind>": count}}`.
 */
class FsmTap(ctx: Context) {
    val systemSlop = ViewConfiguration.get(ctx).scaledTouchSlop.toFloat()
    /** The HUD's default on the X3: max(system slop, SDK IGNORE_DELTA 15 px). */
    val hudSlop = maxOf(systemSlop, 15f)
    val slops = listOf(systemSlop, hudSlop, 30f, 50f).distinct().sorted()
    private val touches = mutableListOf<Touch>()

    fun add(e: RawTouch) { FsmReplay.action(e.action)?.let { touches += Touch(it, e.eventTimeMs, e.pointerCount, e.x, e.y) } }

    /** Classifies what was added since the last call, then forgets it. */
    fun take(): Map<String, Map<String, Int>> =
        slops.associate { "slop_${it.toInt()}" to FsmReplay.counts(touches, FsmConfig(slopPx = it)) }.also { touches.clear() }

    fun config(): Map<String, Any?> = mapOf("slops_px" to slops.map { it.toInt() }, "hud_default_slop_px" to hudSlop.toInt(),
        "hold_ms" to FsmConfig().holdMs, "tap_gap_ms" to FsmConfig().tapGapMs)
}
