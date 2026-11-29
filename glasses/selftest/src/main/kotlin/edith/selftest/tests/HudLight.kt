package edith.selftest.tests

import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.os.SystemClock
import edith.platform.Gesture
import edith.platform.GestureEvent
import edith.selftest.Screen
import edith.selftest.SelfTestActivity
import edith.selftest.proto.Results
import edith.selftest.proto.Status

/** Test patterns shared by LUM and LEAK (hud.md §2 palette; night = #33FF66). */
object Patterns {
    val ALL = listOf("fg" to Color.rgb(0xE8, 0xFF, 0xE8), "night" to Color.rgb(0x33, 0xFF, 0x66), "white" to Color.WHITE, "hud" to 0)

    /** Full-field colour, or a HUD-like frame (text + ring in `fg` on black) for "hud". */
    fun draw(c: Canvas, w: Int, h: Int, name: String, p: Paint, scale: Float) {
        val col = ALL.first { it.first == name }.second
        if (name != "hud") { p.style = Paint.Style.FILL; p.color = col; c.drawRect(0f, 0f, w.toFloat(), h.toFloat(), p); return }
        p.color = ALL[0].second; p.style = Paint.Style.STROKE; p.strokeWidth = 2f * scale
        c.drawCircle(w / 2f, h / 2f, minOf(w, h) * 0.35f, p)
        p.style = Paint.Style.FILL; p.textSize = 20f * scale
        c.drawText("DRONE 2  ORBIT  400 m", 24f * scale, 40f * scale, p)
        c.drawText("N 012°   ALPHA 2  1.2 km", 24f * scale, h - 24f * scale, p)
    }
}

/**
 * LUM (TESTS.md §Additions): each pattern at brightness 255/200/100/50/1 (of 255). Read the meter
 * at the eyebox for every step (step times are logged so readings can be matched later).
 * TAP = next step, SLIDE back = previous, 2×TAP = "minimum readable" for this pattern.
 */
class HudLuminance(ctx: SelfTestActivity) : Screen(ctx, "LUM", "HUD luminance") {
    private val levels = listOf(255, 200, 100, 50, 1)
    private val steps by lazy { Patterns.ALL.map { it.first }.flatMap { p -> levels.map { p to it } } }
    @Volatile private var i = 0
    @Volatile private var shownAt = 0L
    private val p = Paint(Paint.ANTI_ALIAS_FLAG)
    private val log = mutableListOf<Map<String, Any?>>()
    private val minReadable = linkedMapOf<String, Int>()

    override fun intro() = listOf("Luminance meter at the eyebox. ${steps.size} steps: patterns fg / night / white / HUD × brightness 255…1.",
        "Write each reading on the checklist. TAP = next, SLIDE back = previous, 2×TAP = minimum readable here.")

    override fun status() = if (phase == Phase.DONE) listOf("Result: ${result?.status?.wire?.uppercase()}", "min readable ${minReadable}", "TAP = next") else emptyList()

    private fun show() {
        val (pat, lvl) = steps[i]
        runCatching { ctx.platform.display.setBrightness(lvl / 255f) }
        shownAt = SystemClock.uptimeMillis()
        log += mapOf("step" to i + 1, "pattern" to pat, "brightness" to lvl, "at" to Results.isoNow())
        result?.metrics?.set("steps", log.toList()); save()
    }

    override fun start() { newResult(); i = 0; log.clear(); minReadable.clear(); show() }

    override fun drawEye(c: Canvas, w: Int, h: Int, eye: Int): Boolean {
        if (phase != Phase.RUNNING) return false
        val (pat, lvl) = steps[i]
        Patterns.draw(c, w, h, pat, p, ctx.ui.scale)
        if (SystemClock.uptimeMillis() - shownAt < 1500) { // label only briefly, so it does not bias the reading
            ctx.ui.lines(c, 16f, h / 2f, w - 32f, listOf("${i + 1}/${steps.size}  $pat  brightness $lvl"), ctx.ui.title, if (pat == "hud") ctx.ui.warn else Color.BLACK)
        }
        return true
    }

    override fun onGesture(e: GestureEvent): Boolean {
        if (phase != Phase.RUNNING) return false
        when (e.gesture) {
            Gesture.TAP -> { if (i + 1 >= steps.size) { complete(); return true }; i++; show() }
            Gesture.SLIDE_BACKWARD -> { if (i > 0) { i--; show() } }
            Gesture.DOUBLE_TAP -> { minReadable[steps[i].first] = steps[i].second; result?.operator?.set("min_readable_brightness", minReadable.toMap()); save() }
            else -> {}
        }
        return true
    }

    private fun complete() {
        runCatching { ctx.platform.display.setBrightness(-1f) }
        result?.metrics?.set("meter_readings", "write cd/m² per step on the CHECKLIST (LUM); night target <5 cd/m²")
        finish(Status.MEASURED)
    }

    override fun stop() { runCatching { ctx.platform.display.setBrightness(-1f) } }
}

/**
 * LEAK: dark room; the wearer faces an observer 1, 5 and 10 m away; patterns night / HUD / white
 * at full brightness. The observer calls out whether light is visible; TAP = visible, 2×TAP = not.
 * Each step's prompt shows for 2 s, then only the pattern. Take one photo per step at fixed exposure.
 */
class HudLeakage(ctx: SelfTestActivity) : Screen(ctx, "LEAK", "Forward light leakage") {
    private val distances = listOf(1, 5, 10)
    private val steps by lazy { listOf("night", "hud", "white").flatMap { p -> distances.map { p to it } } }
    @Volatile private var i = 0
    @Volatile private var shownAt = 0L
    private val p = Paint(Paint.ANTI_ALIAS_FLAG)

    override fun intro() = listOf("Dark room. Observer straight ahead at 1, 5, 10 m. ${steps.size} steps (pattern × distance), full brightness.",
        "Observer calls out: visible? TAP = visible, 2×TAP = not visible. Photo per step at fixed exposure.")

    override fun status() = if (phase == Phase.DONE) listOf("Result: ${result?.status?.wire?.uppercase()}",
        "night visible at 10 m: ${result?.operator?.get("night@10m")}", "TAP = next") else emptyList()

    override fun start() {
        newResult(); i = 0
        runCatching { ctx.platform.display.setBrightness(1f) }
        shownAt = SystemClock.uptimeMillis(); save()
    }

    override fun drawEye(c: Canvas, w: Int, h: Int, eye: Int): Boolean {
        if (phase != Phase.RUNNING) return false
        val (pat, d) = steps[i]
        if (SystemClock.uptimeMillis() - shownAt < 2000) {
            ctx.ui.lines(c, 16f, h / 3f, w - 32f, listOf("${i + 1}/${steps.size}: observer at $d m, pattern $pat"), ctx.ui.title, ctx.ui.dim)
        } else Patterns.draw(c, w, h, pat, p, ctx.ui.scale)
        return true
    }

    override fun onGesture(e: GestureEvent): Boolean {
        if (phase != Phase.RUNNING) return false
        val yes = when (e.gesture) { Gesture.TAP -> true; Gesture.DOUBLE_TAP -> false; else -> return true }
        val (pat, d) = steps[i]
        val r = result ?: return true
        r.operator["$pat@${d}m"] = yes
        @Suppress("UNCHECKED_CAST") val log = (r.metrics.getOrPut("steps") { mutableListOf<Any?>() } as MutableList<Any?>)
        log += mapOf("pattern" to pat, "distance_m" to d, "visible" to yes, "at" to Results.isoNow())
        i++
        if (i >= steps.size) {
            runCatching { ctx.platform.display.setBrightness(-1f) }
            r.metrics["night_not_visible_at_10m"] = r.operator["night@10m"] == false
            finish(Status.MEASURED)
        } else { shownAt = SystemClock.uptimeMillis(); save() }
        return true
    }

    override fun stop() { runCatching { ctx.platform.display.setBrightness(-1f) } }
}
