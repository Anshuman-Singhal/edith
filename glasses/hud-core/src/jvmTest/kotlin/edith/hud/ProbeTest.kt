package edith.hud

import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.CanvasDrawScope
import androidx.compose.ui.text.*
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.createFontFamilyResolver
import androidx.compose.ui.graphics.drawscope.translate
import androidx.compose.ui.text.platform.Font
import androidx.compose.ui.unit.*
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.layer.drawLayer
import androidx.compose.ui.graphics.rememberGraphicsLayer
import kotlin.test.Test

class ProbeTest {
    @Test fun probe() {
        val bytes = javaClass.getResourceAsStream("/fonts/B612-Bold.ttf")!!.readBytes()
        val ff = FontFamily(Font("B612-Bold", bytes))
        val tm = TextMeasurer(createFontFamilyResolver(), Density(1f), LayoutDirection.Ltr)
        val img = ImageBitmap(640, 480)
        val canvas = Canvas(img)
        CanvasDrawScope().draw(Density(1f), LayoutDirection.Ltr, canvas, Size(640f, 480f)) {
            drawRect(Color.Black)
            drawText(tm, "VEHICLE · 2 o'clock · ~400 m", Offset(60f, 330f), TextStyle(color = Color(0xFFE8FFE8), fontSize = 28.sp, fontFamily = ff))
        }
        println("pixels ok " + img.toPixelMap()[100, 345])
        val scene = ImageComposeScene(1280, 480, Density(1f)) {
            val layer = rememberGraphicsLayer()
            Canvas(Modifier.fillMaxSize()) {
                layer.record(size = IntSize(640, 480)) { drawCircle(Color.Cyan, 50f, Offset(320f, 240f)) }
                drawLayer(layer)
                translate(640f, 0f) { drawLayer(layer) }
            }
        }
        val out = scene.render()
        println("scene ok ${out.width} ${out.height}")
        scene.close()
    }
}
