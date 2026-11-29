package edith.selftest.tests

import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Typeface
import android.os.SystemClock
import edith.platform.Gesture
import edith.platform.GestureEvent
import edith.selftest.Screen
import edith.selftest.SelfTestActivity
import edith.selftest.proto.Status

/**
 * T16 daylight (outdoors, in sun). Part A, the wearer: brightness 50/100/150/200 × fonts
 * 16–32 px with the four swatches `fg` #E8FFE8, `friend` #33DDFF, #FFD400, #FF3030 and a banner;
 * TAP = readable, 2×TAP = not. Part B, three viewers in turn at brightness 200 and the HUD's
 * 20 px: a banner word appears, the viewer reads it aloud; TAP = read within 1 s, 2×TAP = not.
 */
class T16Daylight(ctx: SelfTestActivity) : Screen(ctx, "T16", "Daylight") {
    private val levels = listOf(50, 100, 150, 200)
    private val fonts = listOf(16, 20, 24, 28, 32)
    private val words = listOf("CONTACT 2 O'CLOCK", "DRONE 2 LOST LINK", "PERSON 400 M", "VEHICLE 11 O'CLOCK", "RTL DRONE 3", "HOLD ALL")
    private val trialsA by lazy { levels.flatMap { b -> fonts.map { f -> b to f } } }
    @Volatile private var i = 0          // index into trialsA, then 3 viewer trials
    @Volatile private var shownAt = 0L
    private val p = Paint(Paint.ANTI_ALIAS_FLAG).apply { typeface = Typeface.DEFAULT_BOLD }
    private val answersA = linkedMapOf<String, Boolean>()
    private val viewers = mutableListOf<Map<String, Any?>>()

    override fun intro() = listOf("Outdoors in sun. Part A (wearer): 20 screens of brightness × font; TAP = readable, 2×TAP = not.",
        "Part B: 3 viewers in turn read a banner aloud; TAP = read in <1 s, 2×TAP = not. Pass: 3/3, no reboot.")

    override fun status() = if (phase == Phase.DONE) listOf("Result: ${result?.status?.wire?.uppercase()}",
        "viewers ${viewers.count { it["read_lt_1s"] == true }}/3   min font by level ${result?.metrics?.get("min_readable_font_px")}", "TAP = next")
    else emptyList()

    private fun bright(level: Int) = runCatching { ctx.platform.display.setBrightness(level / 255f) }

    override fun start() {
        newResult(); i = 0; answersA.clear(); viewers.clear()
        result!!.metrics["swatches"] = SWATCHES.map { "${it.first} ${hex(it.second)}" }
        bright(trialsA[0].first); shownAt = SystemClock.uptimeMillis(); save()
    }

    private fun hex(c: Int) = "#%06X".format(c and 0xFFFFFF)

    override fun drawEye(c: Canvas, w: Int, h: Int, eye: Int): Boolean {
        if (phase != Phase.RUNNING) return false
        val u = ctx.ui
        val partB = i >= trialsA.size
        val (level, font) = if (partB) 200 to 20 else trialsA[i]
        val sw = (w - 32f) / SWATCHES.size
        for ((k, s) in SWATCHES.withIndex()) {
            p.color = s.second; c.drawRect(16 + k * sw + 4, h * 0.62f, 16 + (k + 1) * sw - 4, h * 0.80f, p)
            p.textSize = 16f * u.scale; c.drawText(s.first, 16 + k * sw + 6, h * 0.86f, p)
        }
        p.textSize = font * u.scale
        if (partB) {
            val v = i - trialsA.size
            p.color = SWATCHES[2].second
            c.drawText(words[(v * 7 + 3) % words.size], 24f, h * 0.35f, p)
            u.lines(c, 16f, h - 40f * u.scale, w - 32f, listOf("Viewer ${v + 1}/3: read it aloud. TAP = <1 s, 2×TAP = no"), u.mono, u.dim)
        } else {
            p.color = SWATCHES[3].second; c.drawText("ALERT  ${words[i % words.size]}", 24f, h * 0.25f, p)
            p.color = SWATCHES[0].second; c.drawText("Drone 2 orbit 400 m — confirm?", 24f, h * 0.25f + font * u.scale * 1.6f, p)
            p.color = SWATCHES[1].second; c.drawText("Alpha 2  1.2 km", 24f, h * 0.25f + font * u.scale * 3.2f, p)
            u.lines(c, 16f, h - 40f * u.scale, w - 32f, listOf("A ${i + 1}/${trialsA.size}: brightness $level, font $font px. TAP = readable, 2×TAP = not"), u.mono, u.dim)
        }
        return true
    }

    override fun onGesture(e: GestureEvent): Boolean {
        if (phase != Phase.RUNNING) return false
        val yes = when (e.gesture) { Gesture.TAP -> true; Gesture.DOUBLE_TAP -> false; else -> return true }
        val r = result ?: return true
        val ms = SystemClock.uptimeMillis() - shownAt
        if (i < trialsA.size) {
            val (b, f) = trialsA[i]; answersA["b${b}_f$f"] = yes
        } else {
            viewers += mapOf("viewer" to viewers.size + 1, "read_lt_1s" to yes, "tap_after_ms" to ms)
        }
        i++
        if (i == trialsA.size) bright(200) else if (i < trialsA.size) bright(trialsA[i].first)
        shownAt = SystemClock.uptimeMillis()
        r.metrics["readable"] = answersA.toMap(); r.metrics["viewers"] = viewers.toList()
        r.metrics["min_readable_font_px"] = levels.associate { b -> "b$b" to fonts.firstOrNull { answersA["b${b}_f$it"] == true } }
        if (i >= trialsA.size + 3) {
            bright(-1)
            r.metrics["no_reboot"] = "app alive at end (a reboot would leave this test incomplete)"
            finish(if (viewers.size == 3 && viewers.all { it["read_lt_1s"] == true }) Status.PASS else Status.FAIL)
        } else save()
        return true
    }

    override fun stop() { bright(-1) }

    companion object {
        /** hud.md §2 palette `fg`, `friend`, and the warning/alert colors (T16 swatches). */
        val SWATCHES = listOf("fg" to Color.rgb(0xE8, 0xFF, 0xE8), "friend" to Color.rgb(0x33, 0xDD, 0xFF),
            "#FFD400" to Color.rgb(0xFF, 0xD4, 0x00), "#FF3030" to Color.rgb(0xFF, 0x30, 0x30))
    }
}
