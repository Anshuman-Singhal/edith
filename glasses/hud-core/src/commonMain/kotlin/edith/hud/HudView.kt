package edith.hud

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.graphics.drawscope.translate
import androidx.compose.ui.graphics.layer.drawLayer
import androidx.compose.ui.graphics.rememberGraphicsLayer
import androidx.compose.ui.unit.IntSize
import kotlin.math.min

/**
 * Stereo HUD (L5, hud.md §8): the 640×480 HUD is recorded once into a GraphicsLayer and drawn into
 * each slot derived from the measured size (w/2×h in SBS, w×h in MONO), scaled to fit, with one
 * global [dx] (default 0). hud.event is emitted from this draw pass (C105).
 */
@Composable
fun HudStereoView(
    renderer: HudRenderer, state: HudState?, live: Live, sbs: Boolean,
    emitter: HudEventEmitter? = null, dx: Float = 0f, modifier: Modifier = Modifier,
) {
    val layer = rememberGraphicsLayer()
    Canvas(modifier.fillMaxSize()) {
        drawRect(Color.Black)
        var fc: FrameContent? = null
        layer.record(size = IntSize(HudLayout.EYE_W, HudLayout.EYE_H)) {
            drawRect(Color.Black)
            fc = renderer.draw(this, state, live)
        }
        val slots = if (sbs) 2 else 1
        val slotW = size.width / slots
        val k = min(slotW / HudLayout.EYE_W, size.height / HudLayout.EYE_H)
        for (i in 0 until slots) {
            val ox = i * slotW + (slotW - HudLayout.EYE_W * k) / 2 + if (i == 0) dx else -dx
            val oy = (size.height - HudLayout.EYE_H * k) / 2
            translate(ox, oy) { scale(k, k, Offset.Zero) { drawLayer(layer) } }
        }
        fc?.let { emitter?.onFrameDrawn(it) }
    }
}
