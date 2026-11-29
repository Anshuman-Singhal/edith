package edith.app.core

import edith.hud.InputKind

/**
 * Replays raw touch logs through [InputFsm] (GLS-11): the selftest's T6/T7 record every MotionEvent
 * (`a` = `MotionEvent.actionToString(actionMasked)`, `et` = event time, `n`, `x`, `y`), and this
 * says what the HUD's classifier would have made of them, for any slop / hold / tap-gap.
 */
object FsmReplay {
    /** `actionToString` names; pointer actions carry an index suffix, e.g. `ACTION_POINTER_DOWN(0)` (GLS-13). */
    fun action(a: String): TouchAction? = when {
        a == "ACTION_DOWN" -> TouchAction.DOWN
        a.startsWith("ACTION_POINTER_DOWN") -> TouchAction.POINTER_DOWN
        a == "ACTION_MOVE" -> TouchAction.MOVE
        a.startsWith("ACTION_POINTER_UP") -> TouchAction.POINTER_UP
        a == "ACTION_UP" -> TouchAction.UP
        a == "ACTION_CANCEL" -> TouchAction.CANCEL
        else -> null
    }

    /** One raw-log record (`k` = `touch`) as a [Touch]; anything else is null. */
    fun touch(rec: Map<String, Any?>): Touch? {
        if (rec["k"] != "touch") return null
        val a = action(rec["a"] as? String ?: return null) ?: return null
        fun num(k: String) = (rec[k] as? Number) ?: (rec[k] as? String)?.toDoubleOrNull()
        return Touch(a, num("et")?.toLong() ?: return null, num("n")?.toInt() ?: 1, num("x")?.toFloat() ?: 0f, num("y")?.toFloat() ?: 0f)
    }

    /** The input kinds the HUD would send, with 20 ms ticks between events and for 1 s after the last (like the HUD ticker). */
    fun classify(touches: List<Touch>, cfg: FsmConfig): List<InputKind> {
        if (touches.isEmpty()) return emptyList()
        val f = InputFsm(cfg)
        val out = mutableListOf<Out>()
        var t = touches.first().tMs
        for (e in touches) {
            while (t + TICK_MS < e.tMs) { t += TICK_MS; out += f.onTick(t) }
            out += f.onTouch(e); t = maxOf(t, e.tMs)
        }
        val end = t + 1000
        while (t < end) { t += TICK_MS; out += f.onTick(t) }
        return out.filterIsInstance<Out.Input>().map { it.event.kind }
    }

    /** [classify] as counts per kind, in first-seen order (for results.json). */
    fun counts(touches: List<Touch>, cfg: FsmConfig): Map<String, Int> =
        classify(touches, cfg).groupingBy { it.name }.eachCount()

    private const val TICK_MS = 20L
}
