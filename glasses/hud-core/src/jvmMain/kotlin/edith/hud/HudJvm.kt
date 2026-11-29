package edith.hud

import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Canvas
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asComposeImageBitmap
import androidx.compose.ui.graphics.asSkiaBitmap
import androidx.compose.ui.graphics.drawscope.CanvasDrawScope
import androidx.compose.ui.text.TextMeasurer
import androidx.compose.ui.text.drawText
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.createFontFamilyResolver
import androidx.compose.ui.text.platform.Font
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.LayoutDirection
import org.jetbrains.skia.EncodedImageFormat
import org.jetbrains.skia.Image
import java.io.File

/** JVM font + headless rendering helpers (goldens, lints, emulator --replay). */
object HudJvm {
    val fontBytes: ByteArray by lazy {
        HudJvm::class.java.getResourceAsStream("/fonts/B612-Bold.ttf")!!.use { it.readBytes() }
    }
    val family: FontFamily by lazy { FontFamily(Font("B612-Bold", fontBytes)) }

    fun hudText(): HudText = HudText(TextMeasurer(createFontFamilyResolver(), Density(1f), LayoutDirection.Ltr, 64), family)

    val renderer: HudRenderer by lazy { HudRenderer(hudText()) }

    /** Render one eye (640×480, black = transparent). */
    fun renderEye(state: HudState?, live: Live = Live(), emitter: HudEventEmitter? = null): Pair<ImageBitmap, FrameContent> {
        val img = ImageBitmap(HudLayout.EYE_W, HudLayout.EYE_H)
        var fc = FrameContent()
        CanvasDrawScope().draw(Density(1f), LayoutDirection.Ltr, Canvas(img), Size(640f, 480f)) {
            drawRect(Color.Black)
            fc = renderer.draw(this, state, live)
            emitter?.onFrameDrawn(fc)
        }
        return img to fc
    }

    /** Full SBS window (1280×480): the eye is recorded once and drawn into both slots with one dx (L5). */
    fun renderSbs(eye: ImageBitmap, dx: Int = 0): ImageBitmap {
        val img = ImageBitmap(HudLayout.EYE_W * 2, HudLayout.EYE_H)
        CanvasDrawScope().draw(Density(1f), LayoutDirection.Ltr, Canvas(img), Size(1280f, 480f)) {
            drawRect(Color.Black)
            drawImage(eye, topLeft = androidx.compose.ui.geometry.Offset(dx.toFloat(), 0f))
            drawImage(eye, topLeft = androidx.compose.ui.geometry.Offset(640f - dx, 0f))
        }
        return img
    }

    fun encodePng(img: ImageBitmap): ByteArray =
        Image.makeFromBitmap(img.asSkiaBitmap()).encodeToData(EncodedImageFormat.PNG)!!.bytes

    fun writePng(img: ImageBitmap, f: File) { f.parentFile?.mkdirs(); f.writeBytes(encodePng(img)) }

    fun readPng(f: File): ImageBitmap =
        org.jetbrains.skia.Bitmap.makeFromImage(Image.makeFromEncoded(f.readBytes())).asComposeImageBitmap()

    /** Grid contact sheet with captions under each tile. */
    fun contactSheet(tiles: List<Pair<String, ImageBitmap>>, cols: Int, tileW: Int, tileH: Int, title: String? = null): ImageBitmap {
        val text = hudText()
        val cap = 26
        val head = if (title != null) 40 else 0
        val rows = (tiles.size + cols - 1) / cols
        val img = ImageBitmap(cols * (tileW + 8) + 8, head + rows * (tileH + cap + 8) + 8)
        CanvasDrawScope().draw(Density(1f), LayoutDirection.Ltr, Canvas(img), Size(img.width.toFloat(), img.height.toFloat())) {
            drawRect(Color(0xFF101418))
            title?.let {
                val l = text.layout(it, 20f, Palette.FG)
                drawText(l, topLeft = androidx.compose.ui.geometry.Offset(12f, 10f))
            }
            tiles.forEachIndexed { k, (name, t) ->
                val x = 8 + (k % cols) * (tileW + 8)
                val y = head + 8 + (k / cols) * (tileH + cap + 8)
                drawImage(t, srcOffset = IntOffset.Zero, srcSize = androidx.compose.ui.unit.IntSize(t.width, t.height),
                    dstOffset = IntOffset(x, y), dstSize = androidx.compose.ui.unit.IntSize(tileW, tileH))
                drawRect(Color(0xFF3A4048), androidx.compose.ui.geometry.Offset(x - 1f, y - 1f), Size(tileW + 2f, tileH + 2f),
                    style = androidx.compose.ui.graphics.drawscope.Stroke(1f))
                val l = text.layout(name, 16f, Color(0xFFB0B8C0))
                drawText(l, topLeft = androidx.compose.ui.geometry.Offset(x.toFloat(), y + tileH + 4f))
            }
        }
        return img
    }
}
