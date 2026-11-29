package edith.hud

import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.toPixelMap
import java.io.File
import kotlin.math.abs
import kotlin.test.Test
import kotlin.test.assertTrue
import kotlin.test.fail

/**
 * Headless goldens (hud.md §9, C106): every golden state × {eye 640×480, full SBS 1280×480},
 * diffed against the committed provisional set (≤0.5% of pixels may differ by >16/255 in any
 * channel). `EDITH_REGEN_GOLDENS=1 ./edith glasses golden` rewrites the set and its contact sheet.
 */
class GoldenTest {
    private val goldDir = File(repoRoot, "glasses/hud-core/src/test/resources/goldens")
    private val regen = System.getProperty("edith.regenGoldens") == "1"
    private val dist = System.getProperty("edith.goldenOut")?.let(::File)

    @Test fun goldens() {
        val states = GoldenStates.all()
        assertTrue(states.size >= 24, "≥24 golden states")
        val eyes = LinkedHashMap<String, ImageBitmap>()
        val failures = mutableListOf<String>()
        for (g in states) {
            val (eye, _) = HudJvm.renderEye(g.state, g.live)
            eyes[g.name] = eye
            for ((view, img) in listOf("eye" to eye, "sbs" to HudJvm.renderSbs(eye))) {
                val f = File(goldDir, "${g.name}.$view.png")
                if (regen || !f.exists()) {
                    if (!regen) failures += "${f.name}: missing (run with EDITH_REGEN_GOLDENS=1)"
                    else HudJvm.writePng(img, f)
                    continue
                }
                val d = diffFraction(img, HudJvm.readPng(f))
                if (d > 0.005) failures += "${f.name}: ${"%.3f".format(d * 100)}% of pixels differ"
            }
        }
        val all = eyes.map { (k, v) -> k to v }
        val sheet = HudJvm.contactSheet(all, 6, 320, 240, "E.D.I.T.H. HUD goldens (provisional, ${all.size} states, Linux)")
        if (regen) HudJvm.writePng(sheet, File(goldDir, "contact-sheet.png"))
        dist?.let { out ->
            HudJvm.writePng(sheet, File(out, "hud-contact-sheet-all.png"))
            val key = GoldenStates.KEY.map { (n, cap) -> cap to eyes.getValue(n) }
            HudJvm.writePng(HudJvm.contactSheet(key, 3, 640, 480, "E.D.I.T.H. glasses HUD — one eye, 640×480 (black = see-through)"),
                File(out, "hud-contact-sheet.png"))
            println("wrote ${File(out, "hud-contact-sheet.png")}")
        }
        if (failures.isNotEmpty()) fail("golden diffs:\n" + failures.joinToString("\n"))
    }

    companion object {
        fun diffFraction(a: ImageBitmap, b: ImageBitmap): Double {
            if (a.width != b.width || a.height != b.height) return 1.0
            val pa = a.toPixelMap(); val pb = b.toPixelMap()
            var n = 0
            for (y in 0 until a.height) for (x in 0 until a.width) {
                val ca = pa[x, y]; val cb = pb[x, y]
                if (abs(ca.red - cb.red) > 16 / 255f || abs(ca.green - cb.green) > 16 / 255f || abs(ca.blue - cb.blue) > 16 / 255f) n++
            }
            return n.toDouble() / (a.width * a.height)
        }
    }
}
