package edith.app.core

import edith.platform.StereoLayout
import kotlin.math.min

/** Where one eye's 640×480 canvas lands in the window: translate by ([x], [y]) then scale by [scale]. */
data class Slot(val x: Float, val y: Float, val scale: Float, val slotW: Int, val slotH: Int)

data class Composition(val mode: StereoLayout.Mode, val winW: Int, val winH: Int, val slots: List<Slot>) {
    val eyeW: Int get() = slots.first().slotW
    val eyeH: Int get() = slots.first().slotH
}

/**
 * StereoCompositor (L5, hud.md §8): each slot comes from the MEASURED window — `w/2 × h` in SBS,
 * `w × h` in MONO — via platform-api's [StereoLayout.detect] (aspect ≥ 2.5 ⇒ SBS, overridable by
 * the `eyes` intent extra). The HUD canvas is scaled to fit each slot and centred; one global
 * [dx] (default 0) shifts the left eye right and the right eye left. Nothing hard-codes 640.
 */
class StereoCompositor(private val canvasW: Int = 640, private val canvasH: Int = 480) {
    fun compose(winW: Int, winH: Int, force: StereoLayout.Mode? = null, dx: Float = 0f): Composition {
        val lay = StereoLayout.detect(winW, winH, force)
        val rects = listOfNotNull(lay.left, lay.right)
        val slots = rects.mapIndexed { i, r ->
            val k = min(r.width.toFloat() / canvasW, r.height.toFloat() / canvasH)
            val shift = if (rects.size == 2) (if (i == 0) dx else -dx) else 0f
            Slot(r.left + (r.width - canvasW * k) / 2 + shift, r.top + (r.height - canvasH * k) / 2, k, r.width, r.height)
        }
        return Composition(lay.mode, winW, winH, slots)
    }

    companion object {
        fun parseMode(s: String?): StereoLayout.Mode? = when (s?.lowercase()) {
            "sbs" -> StereoLayout.Mode.SBS
            "mono" -> StereoLayout.Mode.MONO
            else -> null
        }
    }
}
