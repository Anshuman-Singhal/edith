package edith.hud

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.graphics.drawscope.translate
import androidx.compose.ui.graphics.layer.drawLayer
import androidx.compose.ui.graphics.rememberGraphicsLayer
import androidx.compose.ui.unit.IntSize

/** Where one eye's 640×480 canvas lands in the window: translate by ([x], [y]) then scale by [scale] (hud.md §8). */
data class Slot(val x: Float, val y: Float, val scale: Float, val slotW: Int, val slotH: Int)

/** One frame's inputs, built inside the draw pass from the measured canvas size (the compositor's slots). */
class StereoFrame(val state: HudState?, val live: Live, val slots: List<Slot>)

/**
 * Stereo HUD (L5, hud.md §8), the one draw path of the APK and the emulator: the 640×480 HUD is
 * recorded once into a GraphicsLayer and drawn into each slot of [frame] (the app's
 * StereoCompositor slots for the measured size). [onDrawn] gets what the frame contained, so
 * hud.event comes from this draw pass (C105). [frame] runs inside the draw phase, so any
 * snapshot state it reads (a frame counter) invalidates the canvas.
 */
@Composable
fun HudStereoView(
    renderer: HudRenderer, frame: (Size) -> StereoFrame, onDrawn: (FrameContent) -> Unit = {}, modifier: Modifier = Modifier,
) {
    val layer = rememberGraphicsLayer()
    Canvas(modifier.fillMaxSize()) {
        val f = frame(size)
        drawRect(Color.Black)
        var fc = FrameContent()
        layer.record(size = IntSize(HudLayout.EYE_W, HudLayout.EYE_H)) {
            drawRect(Color.Black)
            fc = renderer.draw(this, f.state, f.live)
        }
        for (s in f.slots) translate(s.x, s.y) { scale(s.scale, s.scale, Offset.Zero) { drawLayer(layer) } }
        onDrawn(fc)
    }
}
