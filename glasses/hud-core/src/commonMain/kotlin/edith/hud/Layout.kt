package edith.hud

import androidx.compose.ui.graphics.Color

/** Integer pixel box x0,y0–x1,y1 on the 640×480 eye canvas (hud.md §2). */
data class Box(val x0: Int, val y0: Int, val x1: Int, val y1: Int) {
    val w get() = x1 - x0
    val h get() = y1 - y0
    fun contains(x0: Float, y0: Float, x1: Float, y1: Float, slack: Float = 0.5f) =
        x0 >= this.x0 - slack && y0 >= this.y0 - slack && x1 <= this.x1 + slack && y1 <= this.y1 + slack
}

/** Regions v2 (C65, C103). Every text run is tagged with one of these and linted on its ink bbox. */
enum class Region(val box: Box) {
    MINIMAP(Box(30, 20, 190, 180)),
    STATUS(Box(30, 184, 190, 204)),
    DATA(Box(30, 206, 165, 226)),
    TAPE(Box(200, 20, 420, 58)),
    INSET(Box(440, 20, 610, 148)),
    INSET_LABEL(Box(440, 150, 610, 166)),
    CHIPS(Box(440, 170, 610, 204)),
    BANNER(Box(60, 330, 580, 424)),
    VOICE(Box(30, 432, 250, 458)),
    TRANSCRIPT(Box(260, 432, 610, 458)),
    HINT(Box(30, 432, 610, 458)),
    /** Bring-up debug overlay only (`debug=true`); never in a golden state. */
    DEBUG(Box(30, 232, 610, 326)),
}

object HudLayout {
    const val EYE_W = 640
    const val EYE_H = 480
    val SAFE = Box(30, 20, 610, 460)
    val CLEAR_ZONE = Box(190, 150, 430, 326)
    val CARET_BAND = Box(190, 232, 430, 248)
    const val PX_PER_DEG = 26.4f
    const val CARET_BAND_MAX_DEG = 11.0
    const val CARET_BAND_MAX_UNC_DEG = 10.0
    const val CARET_BAND_MAX_YAW_RATE = 60.0
    const val TAPE_HALF_DEG = 55.0
    const val TAPE_PX_PER_DEG = 2f
    const val MAP_R = 76f
    const val ROW1_MAX = 470f
    const val ROW2_MAX = 400f
    const val ROW3_MAX = 490f
    const val CARD_ROW_MAX = 490f
    const val CARD_TTL_MS = 10_000L
    const val FRAME_FROZEN_MS = 1_000L
    const val DATA_STALE_MS = 10_000L
    const val TRANSCRIPT_FADE_MS = 3_000L
    const val COMPANION_LOST_MS = 3_000L
    const val MIN_TEXT_PX = 16f
    const val MIN_STROKE = 2f
}

/** Palette tokens (hud.md §4). Night maps everything to dim green; rings are off. */
class Palette private constructor(val night: Boolean) {
    private fun n(c: Color) = if (night) NIGHT else c
    val fg = n(FG)
    val friend = n(FRIEND)
    val unknown = n(UNKNOWN)
    val warning = n(WARNING)
    val ok = n(OK)
    val ring = if (night) Color.Transparent else FG.copy(alpha = 0.4f)

    fun tier(t: Tier) = when (t) { Tier.WARNING -> warning; Tier.CAUTION -> unknown; Tier.ADVISORY -> fg }

    companion object {
        val FG = Color(0xFFE8FFE8)
        val FRIEND = Color(0xFF33DDFF)
        val UNKNOWN = Color(0xFFFFD400)
        val WARNING = Color(0xFFFF3030)
        val OK = Color(0xFF44FF66)
        /** `#33FF66` at the minimum readable level (target <5 cd/m², to be measured on device). */
        const val NIGHT_LEVEL = 0.45f
        val NIGHT = Color(0.2f * NIGHT_LEVEL, 1f * NIGHT_LEVEL, 0.4f * NIGHT_LEVEL)
        val DAY_TOKENS = listOf(FG, FRIEND, UNKNOWN, WARNING, OK)
        val day = Palette(false)
        val nightPalette = Palette(true)
        fun of(mode: Mode) = if (mode == Mode.NIGHT) nightPalette else day
    }
}
