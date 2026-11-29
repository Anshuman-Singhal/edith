package edith.hud

import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.toPixelMap
import org.jetbrains.skia.Data
import org.jetbrains.skia.Font
import org.jetbrains.skia.Typeface
import java.io.File
import kotlin.math.max
import kotlin.math.pow
import kotlin.test.Test
import kotlin.test.assertTrue
import kotlin.test.fail

/** D11 lints (hud.md §9, PLAN §5.3): ink-bbox regions, clear zone, APL, palette, sizes, strokes, cmap, sweep. */
class LintTest {
    private val typeface: Typeface = org.jetbrains.skia.FontMgr.default.makeFromData(Data.makeFromBytes(HudJvm.fontBytes))!!
    private val fonts = HashMap<Float, Font>()
    private fun font(px: Float) = fonts.getOrPut(px) { Font(typeface, px) }
    private val goldens by lazy { GoldenStates.all().map { g -> Triple(g, HudJvm.renderEye(g.state, g.live).first, HudJvm.renderEye(g.state, g.live).second) } }

    @Test fun textRunsInsideRegionsOnInkBbox() {
        val bad = mutableListOf<String>()
        for ((g, _, fc) in goldens) for (r in fc.runs) {
            val b = font(r.px).measureText(r.text)
            val x0 = r.x + b.left; val y0 = r.baseline + b.top; val x1 = r.x + b.right; val y1 = r.baseline + b.bottom
            if (!r.region.box.contains(x0, y0, x1, y1)) bad += "${g.name}: '${r.text}' ink ${x0.toInt()},${y0.toInt()}–${x1.toInt()},${y1.toInt()} outside ${r.region} ${r.region.box}"
            if (!HudLayout.SAFE.contains(x0, y0, x1, y1)) bad += "${g.name}: '${r.text}' outside the safe area"
            if (r.px < HudLayout.MIN_TEXT_PX) bad += "${g.name}: '${r.text}' at ${r.px}px < 16px"
            if (r.region == Region.BANNER && r.px == 28f && r.width > HudLayout.ROW1_MAX + 0.5f) bad += "${g.name}: row1 '${r.text}' ${r.width}px"
        }
        if (bad.isNotEmpty()) fail(bad.joinToString("\n"))
    }

    @Test fun everyCodepointInCmap() {
        val missing = mutableSetOf<String>()
        for ((g, _, fc) in goldens) for (r in fc.runs) r.text.codePoints().forEach { cp ->
            if (cp != ' '.code && typeface.getUTF32Glyph(cp) == 0.toShort()) missing += "${g.name}: U+%04X in '${r.text}'".format(cp)
        }
        // Every string literal the renderer can draw is in the cmap too (✕ is drawn as a vector).
        listOf("→", "·", "—", "…", "±", "°", "%", "'").forEach { s -> s.codePoints().forEach { if (typeface.getUTF32Glyph(it) == 0.toShort()) missing += "literal $s" } }
        assertTrue(missing.isEmpty(), missing.joinToString("\n"))
    }

    @Test fun clearZoneEmptyExceptCaretBand() {
        val cz = HudLayout.CLEAR_ZONE; val band = HudLayout.CARET_BAND
        val bad = mutableListOf<String>()
        for ((g, img, _) in goldens) {
            val pm = img.toPixelMap()
            var n = 0
            for (y in cz.y0 until cz.y1) {
                if (y in band.y0 until band.y1) continue
                for (x in cz.x0 until cz.x1) { val c = pm[x, y]; if (max(c.red, max(c.green, c.blue)) > 8 / 255f) n++ }
            }
            if (n > 0) bad += "${g.name}: $n lit pixels in the clear zone"
        }
        assertTrue(bad.isEmpty(), bad.joinToString("\n"))
    }

    private fun lin(c: Float) = if (c <= 0.04045f) c / 12.92 else ((c + 0.055) / 1.055).pow(2.4)

    /** Mean linear luminance over one eye (hud.md §9). */
    fun apl(img: ImageBitmap): Double {
        val pm = img.toPixelMap(); var s = 0.0
        for (y in 0 until img.height) for (x in 0 until img.width) {
            val c = pm[x, y]; s += 0.2126 * lin(c.red) + 0.7152 * lin(c.green) + 0.0722 * lin(c.blue)
        }
        return s / (img.width * img.height)
    }

    @Test fun aplLimits() {
        val bad = mutableListOf<String>()
        for ((g, img, _) in goldens) {
            val st = g.state ?: continue
            val night = st.mode == Mode.NIGHT
            val persistent = st.copy(alert = null, proposal = null, toast = null, undo = null, inset = null)
            val p = apl(HudJvm.renderEye(persistent, g.live.copy(insetFrame = null)).first)
            val pLim = if (night) 0.03 else 0.13
            if (p > pLim) bad += "${g.name}: persistent APL ${"%.3f".format(p)} > $pLim"
            val t = apl(img)
            val tLim = if (night) 0.08 else 0.25
            if (t > tLim) bad += "${g.name}: transient APL ${"%.3f".format(t)} > $tLim"
        }
        assertTrue(bad.isEmpty(), bad.joinToString("\n"))
    }

    @Test fun paletteOnly() {
        val day = Palette.DAY_TOKENS.map { floatArrayOf(it.red, it.green, it.blue) }
        val night = listOf(Palette.NIGHT).map { floatArrayOf(it.red, it.green, it.blue) }
        val bad = mutableListOf<String>()
        for ((g, img, _) in goldens) {
            val st = g.state ?: continue
            val toks = if (st.mode == Mode.NIGHT) night else day
            val skipInset = st.mode == Mode.DAY && st.inset != null && g.live.insetFrame != null
            val pm = img.toPixelMap(); var ink = 0; var off = 0
            for (y in 0 until img.height) for (x in 0 until img.width) {
                if (skipInset && x in 442 until 608 && y in 22 until 146) continue // video pixels
                val c = pm[x, y]; val p = floatArrayOf(c.red, c.green, c.blue)
                if (p.max() < 40 / 255f) continue
                ink++
                val ok = toks.any { k ->
                    val a = ((p[0] * k[0] + p[1] * k[1] + p[2] * k[2]) / (k[0] * k[0] + k[1] * k[1] + k[2] * k[2])).coerceIn(0f, 1f)
                    (0..2).all { kotlin.math.abs(p[it] - a * k[it]) <= 0.2f }
                }
                if (!ok) off++
            }
            if (off > ink * 0.01) bad += "${g.name}: $off of $ink ink pixels off-palette"
        }
        assertTrue(bad.isEmpty(), bad.joinToString("\n"))
    }

    private val src = File(repoRoot, "glasses/hud-core/src")

    @Test fun strokesAtLeastTwoPx() {
        val bad = mutableListOf<String>()
        val call = Regex("""drawLine\(([^()]|\([^()]*\))*\)""")
        for (f in File(src, "commonMain").walk().filter { it.extension == "kt" }) {
            val t = f.readText()
            for (m in call.findAll(t)) {
                val w = Regex(""",\s*([0-9.]+)f\s*(,|\))""").findAll(m.value).map { it.groupValues[1].toFloat() }.lastOrNull()
                if (w != null && w < HudLayout.MIN_STROKE) bad += "${f.name}: ${m.value}"
            }
            Regex("""Stroke\(\s*(width\s*=\s*)?([0-9.]+)f""").findAll(t).forEach { if (it.groupValues[2].toFloat() < 2f) bad += "${f.name}: ${it.value}" }
            Regex("""stroke\(\s*([0-9.]+)f""").findAll(t).forEach { if (it.groupValues[1].toFloat() < 2f) bad += "${f.name}: ${it.value}" }
        }
        assertTrue(bad.isEmpty(), bad.joinToString("\n"))
    }

    @Test fun noPointerModifiersInHudCore() {
        val banned = Regex("""\b(pointerInput|clickable|combinedClickable|onPointerEvent|pointerInteropFilter|detectTapGestures|draggable|onClick)\b""")
        val hits = File(src, "commonMain").walk().plus(File(src, "jvmMain").walk()).filter { it.extension == "kt" }
            .flatMap { f -> f.readLines().mapIndexedNotNull { i, l -> if (banned.containsMatchIn(l)) "${f.name}:${i + 1}: $l" else null } }.toList()
        assertTrue(hits.isEmpty(), "hud-core must not handle pointers (InputFsm lives in app-android):\n" + hits.joinToString("\n"))
    }

    /** C102: every label × 12 clocks × every rounded range → row 1 ≤470 px at 28 px (Skia). */
    @Test fun bannerSweep() {
        val f = font(28f)
        val bearingLabels = listOf("PERSON", "VEHICLE", "GEOFENCE", "TEAMMATE")
        val plainLabels = (1..9).flatMap { listOf("D$it LINK", "D$it BATT", "D$it TASK") } + "TAK LINK" + (1..99).map { "$it NEW" }
        val ranges = (1..19).map { it * 50.0 } + (10..15).map { it * 100.0 }
        var worst = 0f to ""
        var n = 0
        for (l in plainLabels + bearingLabels) {
            assertTrue(HudState.LABEL.matches(l), l)
            val lw = f.measureTextWidth(l)
            assertTrue(lw <= 160f, "label $l is ${lw}px > 160")
        }
        for (l in plainLabels) { val w = f.measureTextWidth(HudGeo.bannerRow1(l, null, null, null, 0.0)); if (w > worst.first) worst = w to l; n++ }
        for (l in bearingLabels) for (h in 1..12) for (r in ranges) {
            val s = HudGeo.bannerRow1(l, h * 30.0, r, null, 0.0)
            val w = f.measureTextWidth(s); n++
            if (w > worst.first) worst = w to s
        }
        println("banner sweep: $n rows, worst ${worst.first}px '${worst.second}'")
        assertTrue(worst.first <= HudLayout.ROW1_MAX, "row 1 '${worst.second}' is ${worst.first}px > 470")
    }

    @Test fun confirmHintNeverAdvertisesDisabledMethod() {
        assertTrue("hold 2 fingers" !in HudRenderer.confirmHint(listOf(ConfirmWith.VOICE)))
        assertTrue("say CONFIRM" !in HudRenderer.confirmHint(listOf(ConfirmWith.TOUCH_TEMPLE)))
        val w = font(16f).measureTextWidth(HudRenderer.confirmHint(ConfirmWith.entries))
        assertTrue(w <= 555f, "hint $w px")
    }
}
