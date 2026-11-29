package edith.hud

import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.max
import kotlin.math.sin

/**
 * Every HUD symbol as a 2–3 px vector path (hud.md §5). No symbol depends on a font. All strokes
 * go through [stroke], which never draws thinner than [HudLayout.MIN_STROKE] (lint, hud.md §9).
 */
object Glyphs {
    fun stroke(w: Float = 2f, dashed: Boolean = false) = Stroke(
        width = max(HudLayout.MIN_STROKE, w), cap = StrokeCap.Round, join = StrokeJoin.Round,
        pathEffect = if (dashed) PathEffect.dashPathEffect(floatArrayOf(4f, 4f)) else null,
    )

    private fun poly(pts: List<Offset>, close: Boolean = true) = Path().apply {
        moveTo(pts[0].x, pts[0].y)
        for (p in pts.drop(1)) lineTo(p.x, p.y)
        if (close) close()
    }

    // ---- tier glyphs (32 px slot): ▲ WARNING, ◆ CAUTION, ⓘ ADVISORY ----
    fun DrawScope.tier(tier: Tier, c: Offset, color: Color, s: Float = 24f) {
        val h = s / 2
        when (tier) {
            Tier.WARNING -> drawPath(poly(listOf(Offset(c.x, c.y - h), Offset(c.x + h, c.y + h * 0.85f), Offset(c.x - h, c.y + h * 0.85f))), color)
            Tier.CAUTION -> drawPath(poly(listOf(Offset(c.x, c.y - h), Offset(c.x + h, c.y), Offset(c.x, c.y + h), Offset(c.x - h, c.y))), color)
            Tier.ADVISORY -> {
                drawCircle(color, h - 1.5f, c, style = stroke(3f))
                drawCircle(color, 2f, Offset(c.x, c.y - h * 0.42f))
                drawLine(color, Offset(c.x, c.y - h * 0.08f), Offset(c.x, c.y + h * 0.5f), 3f, StrokeCap.Round)
            }
        }
    }

    // ---- voice shapes: filled dot, ring, three dots, square, ✕ ----
    fun DrawScope.voice(state: VoiceState, c: Offset, color: Color) {
        when (state) {
            VoiceState.LISTENING -> drawCircle(color, 6f, c)
            VoiceState.IDLE, VoiceState.AWAIT_CONFIRM -> drawCircle(color, 6f, c, style = stroke())
            VoiceState.PROCESSING, VoiceState.SAY_AGAIN -> for (i in -1..1) drawCircle(color, 2.5f, Offset(c.x + i * 6f, c.y))
            VoiceState.MUTED -> drawRect(color, Offset(c.x - 6f, c.y - 6f), Size(12f, 12f))
            VoiceState.OFFLINE -> cross(c, 12f, color)
        }
    }

    /** ✕ (not in the B612 cmap). */
    fun DrawScope.cross(c: Offset, s: Float, color: Color, w: Float = 2f) {
        val h = s / 2
        drawLine(color, Offset(c.x - h, c.y - h), Offset(c.x + h, c.y + h), max(2f, w), StrokeCap.Round)
        drawLine(color, Offset(c.x - h, c.y + h), Offset(c.x + h, c.y - h), max(2f, w), StrokeCap.Round)
    }

    /** Tape clamps ◄ ► (pointing toward the off-tape bearing). */
    fun DrawScope.clamp(c: Offset, left: Boolean, color: Color, s: Float = 10f) {
        val d = if (left) -1 else 1
        drawPath(poly(listOf(Offset(c.x + d * s / 2, c.y), Offset(c.x - d * s / 2, c.y - s / 2), Offset(c.x - d * s / 2, c.y + s / 2))), color)
    }

    /** Countdown bar: outline plus the remaining fraction filled. */
    fun DrawScope.bar(x: Float, y: Float, w: Float, h: Float, frac: Float, color: Color) {
        drawRect(color, Offset(x + 1, y + 1), Size(w - 2, h - 2), style = stroke())
        val f = frac.coerceIn(0f, 1f)
        if (f > 0f) drawRect(color, Offset(x + 4, y + 4), Size((w - 8) * f, h - 8))
    }

    /** Confirm-hint ◉. */
    fun DrawScope.hintRing(c: Offset, color: Color) {
        drawCircle(color, 6f, c, style = stroke())
        drawCircle(color, 2.5f, c)
    }

    /** Two-finger-hold progress ring (0..1). */
    fun DrawScope.progressRing(c: Offset, r: Float, frac: Float, color: Color) {
        drawCircle(color.copy(alpha = 0.4f), r, c, style = stroke())
        drawArc(color, -90f, 360f * frac.coerceIn(0f, 1f), false, Offset(c.x - r, c.y - r), Size(2 * r, 2 * r), style = stroke(3f))
    }

    fun DrawScope.statusDot(c: Offset, color: Color, filled: Boolean) =
        if (filled) drawCircle(color, 4f, c) else drawCircle(color, 4f, c, style = stroke())

    /** Frozen-frame slash for the inset label. */
    fun DrawScope.slash(x: Float, y0: Float, y1: Float, color: Color) =
        drawLine(color, Offset(x + 4, y0), Offset(x - 4, y1), 2f, StrokeCap.Round)

    // ---- 2525-like map symbols at 12 px (hud.md §5) ----
    fun DrawScope.selfChevron(c: Offset, color: Color) =
        drawPath(poly(listOf(Offset(c.x - 6, c.y + 6), Offset(c.x, c.y - 7), Offset(c.x + 6, c.y + 6)), close = false), color, style = stroke(2.5f))

    /** Teammate: filled circle with a heading tick (rotation in screen degrees, 0 = up). */
    fun DrawScope.teammate(c: Offset, headingScreenDeg: Double?, color: Color, dashed: Boolean) {
        if (dashed) drawCircle(color, 5f, c, style = stroke(dashed = true)) else drawCircle(color, 5f, c)
        headingScreenDeg?.let { tick(c, it, 5f, 11f, color) }
    }

    /** Own drone: "∩" (an arch) — its number is drawn as 16 px text by the renderer. */
    fun DrawScope.ownDrone(c: Offset, headingScreenDeg: Double?, color: Color, dashed: Boolean) {
        val p = Path().apply {
            moveTo(c.x - 6, c.y + 6); lineTo(c.x - 6, c.y)
            arcTo(androidx.compose.ui.geometry.Rect(c.x - 6, c.y - 6, c.x + 6, c.y + 6), 180f, 180f, false)
            lineTo(c.x + 6, c.y + 6)
        }
        drawPath(p, color, style = stroke(2.5f, dashed))
    }

    /** Machine detection: open quatrefoil (yellow, C05) with a vector P/V letter; filled when marked. */
    fun DrawScope.quatrefoil(c: Offset, color: Color, filled: Boolean, letter: Char?, dashed: Boolean) {
        val r = 3.6f
        val p = Path()
        for (k in 0 until 4) {
            val a = k * PI / 2
            val lc = Offset(c.x + (cos(a) * 3.6).toFloat(), c.y + (sin(a) * 3.6).toFloat())
            p.addOval(androidx.compose.ui.geometry.Rect(lc.x - r, lc.y - r, lc.x + r, lc.y + r))
        }
        if (filled) {
            drawPath(p, color)
        } else {
            drawPath(p, color, style = stroke(2f, dashed))
            letter?.let { letter(it, c, 6f, color) }
        }
    }

    /** Human-reclassified hostile: red open diamond. */
    fun DrawScope.hostile(c: Offset, color: Color, dashed: Boolean) =
        drawPath(poly(listOf(Offset(c.x, c.y - 7), Offset(c.x + 7, c.y), Offset(c.x, c.y + 7), Offset(c.x - 7, c.y))), color, style = stroke(2.5f, dashed))

    /** Control point (NAI, waypoint): small open square with a centre dot. */
    fun DrawScope.point(c: Offset, color: Color) {
        drawRect(color, Offset(c.x - 4, c.y - 4), Size(8f, 8f), style = stroke())
    }

    fun DrawScope.cluster(c: Offset, color: Color) = drawCircle(color, 9f, c, style = stroke(dashed = true))

    /** Vector capital letters for the 12 px symbols (text below 16 px is never drawn as text). */
    fun DrawScope.letter(ch: Char, c: Offset, h: Float, color: Color) {
        val x0 = c.x - h * 0.3f; val x1 = c.x + h * 0.3f; val y0 = c.y - h / 2; val y1 = c.y + h / 2
        val p = when (ch) {
            'V' -> poly(listOf(Offset(x0, y0), Offset(c.x, y1), Offset(x1, y0)), close = false)
            'P' -> Path().apply {
                moveTo(x0, y1); lineTo(x0, y0); lineTo(x1 - 1, y0); lineTo(x1, y0 + 1)
                lineTo(x1, c.y - 1); lineTo(x1 - 1, c.y); lineTo(x0, c.y)
            }
            else -> null
        } ?: return
        drawPath(p, color, style = stroke(2f))
    }

    private fun DrawScope.tick(c: Offset, screenDeg: Double, r0: Float, r1: Float, color: Color) {
        val a = (screenDeg - 90) * PI / 180
        drawLine(color, Offset(c.x + (cos(a) * r0).toFloat(), c.y + (sin(a) * r0).toFloat()),
            Offset(c.x + (cos(a) * r1).toFloat(), c.y + (sin(a) * r1).toFloat()), 2f, StrokeCap.Round)
    }

    /** Tape / band caret: a triangle pointing up (tape) or down (conformal band). */
    fun DrawScope.caret(x: Float, yTip: Float, up: Boolean, color: Color, s: Float = 10f) {
        val d = if (up) 1 else -1
        drawPath(poly(listOf(Offset(x, yTip), Offset(x + s / 2, yTip + d * s), Offset(x - s / 2, yTip + d * s))), color)
    }
}
