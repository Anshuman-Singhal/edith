package edith.hud

import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ColorFilter
import androidx.compose.ui.graphics.ColorMatrix
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.text.TextMeasurer
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.drawText
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.sp
import edith.hud.Glyphs.bar
import edith.hud.Glyphs.caret
import edith.hud.Glyphs.clamp
import edith.hud.Glyphs.cluster
import edith.hud.Glyphs.cross
import edith.hud.Glyphs.hintRing
import edith.hud.Glyphs.hostile
import edith.hud.Glyphs.ownDrone
import edith.hud.Glyphs.point
import edith.hud.Glyphs.progressRing
import edith.hud.Glyphs.quatrefoil
import edith.hud.Glyphs.selfChevron
import edith.hud.Glyphs.slash
import edith.hud.Glyphs.statusDot
import edith.hud.Glyphs.stroke
import edith.hud.Glyphs.teammate
import edith.hud.Glyphs.tier
import edith.hud.Glyphs.voice
import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.sin
import kotlin.math.PI

/** Glasses-local inputs that are not in HudState (live heading, time since receipt, link, video). */
data class Live(
    val headingDeg: Double? = null,
    val sinceStateMs: Long = 0,
    val connected: Boolean = true,
    val yawRateDps: Double = 0.0,
    val insetFrame: ImageBitmap? = null,
    val holdProgress: Float? = null,
    /** Why the companion is lost (`AUTH REFUSED · 4401 bad token`, `NOT PROVISIONED`, …), shown under COMPANION LOST (GLS-4). */
    val linkNote: String? = null,
    /** Set when the microphone failed to open: the voice row reads `MIC ERR` (GLS-4). */
    val micError: String? = null,
    /** Debug overlay lines (`--es debug true`): input source, slop, mic, last FSM outputs (GLS-4). */
    val debug: List<String> = emptyList(),
)

/** One text run as drawn: the lints measure its ink bbox against [region] (C103). */
data class TextRun(val region: Region, val text: String, val px: Float, val x: Float, val baseline: Float, val width: Float)

/** What a drawn frame contained; [HudEventEmitter] turns this into hud.event (C105). */
class FrameContent {
    val runs = mutableListOf<TextRun>()
    var cardRef: String? = null
    /** The proposal in the drawn HudState, drawn or not: `card_cleared` is sent only when this changes (GLS-1). */
    var cardHeld: String? = null
    var alertRef: String? = null
    var insetRef: String? = null
}

/** Measures and lays out B612 at pixel sizes. The measurer must use Density(1f) so 1 sp = 1 px. */
class HudText(private val measurer: TextMeasurer, private val family: FontFamily) {
    fun layout(text: String, px: Float, color: Color = Color.White): TextLayoutResult = measurer.measure(
        AnnotatedString(text), TextStyle(color = color, fontSize = px.sp, fontFamily = family),
        overflow = TextOverflow.Clip, softWrap = false, maxLines = 1, constraints = Constraints(),
    )

    fun width(text: String, px: Float): Float = layout(text, px).size.width.toFloat()

    /** Tail-ellipsize (`…`) to fit [max] px, measured. */
    fun fitTail(text: String, px: Float, max: Float): String {
        if (width(text, px) <= max) return text
        var n = text.length
        while (n > 0 && width(text.take(n).trimEnd() + "…", px) > max) n--
        return text.take(n).trimEnd() + "…"
    }

    /** Head-ellipsize (`…` at the start, transcript rule hud.md §2). */
    fun fitHead(text: String, px: Float, max: Float): String {
        if (width(text, px) <= max) return text
        var n = text.length
        while (n > 0 && width("…" + text.takeLast(n).trimStart(), px) > max) n--
        return "…" + text.takeLast(n).trimStart()
    }
}

class HudRenderer(val text: HudText) {
    private val tapeCx = 310f
    private val mapC = Offset(110f, 100f)

    /** Draw one 640×480 eye. Call from the draw pass; the result says what this frame contains. */
    fun draw(scope: DrawScope, state: HudState?, live: Live = Live()): FrameContent = with(scope) {
        val fc = FrameContent()
        if (state == null) {
            val p = Palette.day
            bannerLine(fc, Tier.CAUTION, "COMPANION LOST — LOCAL ONLY", p, live.linkNote)
            voiceRow(fc, VoiceState.OFFLINE, rec = false, p)
            debug(fc, live, p)
            return fc
        }
        fc.cardHeld = state.proposal?.proposal_id
        val p = Palette.of(state.mode)
        val heading = live.headingDeg ?: state.operator.heading_deg
        minimap(fc, state, heading, p)
        statusStrip(fc, state, live, p)
        tape(fc, state, heading, p)
        caretBand(state, heading, live, p)
        state.inset?.let { inset(fc, it, live, p, state.mode == Mode.NIGHT) }
        chips(fc, state.assets, p)
        bannerArea(fc, state, heading, live, p)
        bottomRow(fc, state, live, p)
        debug(fc, live, p)
        fc
    }

    /** Debug overlay (bring-up only): up to 4 lines across the centre, never in the goldens. */
    private fun DrawScope.debug(fc: FrameContent, live: Live, p: Palette) {
        live.debug.take(4).forEachIndexed { i, s ->
            txt(fc, Region.DEBUG, text.fitTail(s, 16f, Region.DEBUG.box.w.toFloat()), 16f, Region.DEBUG.box.x0.toFloat(), 250f + 22f * i, p.fg, 0.8f)
        }
    }

    // ------------------------------------------------------------------ text helper
    private fun DrawScope.txt(
        fc: FrameContent, region: Region, s: String, px: Float, x: Float, baseline: Float, color: Color, alpha: Float = 1f,
    ): Float {
        if (s.isEmpty()) return 0f
        val l = text.layout(s, px, color)
        drawText(l, color = color, topLeft = Offset(x, baseline - l.firstBaseline), alpha = alpha)
        val w = l.size.width.toFloat()
        fc.runs += TextRun(region, s, px, x, baseline, w)
        return w
    }

    // ------------------------------------------------------------------ mini-map (heading-up)
    private fun DrawScope.minimap(fc: FrameContent, st: HudState, heading: Double, p: Palette) {
        val r = HudLayout.MAP_R
        if (!p.night) {
            drawCircle(p.ring, r - 1, mapC, style = stroke())
            drawCircle(p.ring, r / 2, mapC, style = stroke())
        }
        val scale = r / st.minimap.range_m.toFloat()
        val h = heading * PI / 180
        fun screen(e: Double, n: Double): Offset {
            val x = e * cos(h) - n * sin(h)
            val y = e * sin(h) + n * cos(h)
            var sx = (x * scale).toFloat(); var sy = (y * scale).toFloat()
            val d = hypot(sx, sy)
            val lim = r - 8
            if (d > lim) { sx *= lim / d; sy *= lim / d }
            return Offset(mapC.x + sx, mapC.y - sy)
        }
        val rng = st.minimap.range_m
        val rl = if (rng < 1000) "${rng.toInt()} m" else "${(rng / 1000).toInt()} km"
        txt(fc, Region.MINIMAP, rl, 16f, 190f - text.width(rl, 16f) - 2f, 178f, p.fg, 0.6f)
        for (c in st.minimap.clusters) {
            val o = screen(c.rel_e_m, c.rel_n_m)
            cluster(o, p.unknown)
            label(fc, o, c.count.toString(), p.unknown)
        }
        val order = listOf(EntityKind.POINT, EntityKind.UNKNOWN, EntityKind.FRIEND, EntityKind.HOSTILE, EntityKind.OWN_DRONE, EntityKind.SELF)
        for (e in st.minimap.entities.sortedBy { order.indexOf(it.kind) }) {
            val o = if (e.kind == EntityKind.SELF) mapC else screen(e.rel_e_m, e.rel_n_m)
            val sh = e.heading_deg?.let { it - heading }
            when (e.kind) {
                EntityKind.SELF -> selfChevron(mapC, p.fg)
                EntityKind.FRIEND -> teammate(o, sh, p.friend, e.stale)
                EntityKind.OWN_DRONE -> {
                    ownDrone(o, sh, p.friend, e.stale)
                    label(fc, o, (e.label ?: "").removePrefix("D"), p.friend)
                }
                EntityKind.UNKNOWN -> quatrefoil(o, p.unknown, e.marked, e.label?.firstOrNull()?.takeIf { it == 'P' || it == 'V' }, e.stale)
                EntityKind.HOSTILE -> hostile(o, p.warning, e.stale)
                EntityKind.POINT -> point(o, p.fg)
            }
        }
    }

    private fun DrawScope.label(fc: FrameContent, o: Offset, s: String, color: Color) {
        if (s.isEmpty()) return
        val w = text.width(s, 16f)
        val x = if (o.x + 9 + w <= 188f) o.x + 9 else o.x - 9 - w
        val base = (o.y + 6).coerceIn(34f, 178f)
        txt(fc, Region.MINIMAP, s, 16f, x.coerceAtLeast(31f), base, color)
    }

    // ------------------------------------------------------------------ status strip + DATA line
    private fun DrawScope.statusStrip(fc: FrameContent, st: HudState, live: Live, p: Palette) {
        val base = 200f
        var x = 30f
        fun item(name: String, color: Color, filled: Boolean) {
            x += txt(fc, Region.STATUS, name, 16f, x, base, p.fg) + 8
            statusDot(Offset(x, base - 6), color, filled)
            x += 14
        }
        val (tc, tf) = when (st.status.tak) {
            TakState.OK -> p.ok to true; TakState.DEGRADED -> p.unknown to true
            TakState.LOST -> p.unknown to false; TakState.OFF -> p.fg to false
        }
        item("TAK", tc, tf)
        val (gc, gf) = when (st.status.gps) { GpsState.OK, GpsState.SIM -> p.ok to true; GpsState.NONE -> p.unknown to false }
        item("GPS", gc, gf)
        st.status.companion_battery_pct?.let {
            txt(fc, Region.STATUS, "${it.toInt()}%", 16f, x, base, if (it < 20) p.unknown else p.fg)
        }
        val age = st.status.data_age_ms + live.sinceStateMs
        if (st.status.data_age_ms >= HudLayout.DATA_STALE_MS) {
            val s = if (age < 60_000) "DATA ${age / 1000}s" else "DATA ${age / 60_000}m"
            txt(fc, Region.DATA, s, 16f, 30f, 222f, p.unknown)
        }
    }

    // ------------------------------------------------------------------ heading tape
    private fun caretColor(s: CaretStyle, p: Palette) = when (s) {
        CaretStyle.FRIEND, CaretStyle.OWN_DRONE -> p.friend
        CaretStyle.UNKNOWN -> p.unknown
        CaretStyle.WARNING -> p.warning
        CaretStyle.POINT -> p.fg
    }

    private fun DrawScope.tape(fc: FrameContent, st: HudState, heading: Double, p: Palette) {
        val hdgTxt = HudGeo.wrap360(heading).let { kotlin.math.round(it).toInt() % 360 }.toString().padStart(3, '0')
        val w = text.width(hdgTxt, 16f)
        val boxL = tapeCx - w / 2 - 6
        drawRect(p.fg, Offset(boxL, 21f), Size(w + 12, 19f), style = stroke())
        txt(fc, Region.TAPE, hdgTxt, 16f, tapeCx - w / 2, 36f, p.fg)
        val unc = st.operator.heading_unc_deg
        if (unc > HudLayout.CARET_BAND_MAX_UNC_DEG) {
            txt(fc, Region.TAPE, "±${kotlin.math.round(unc).toInt()}°", 16f, boxL + w + 18, 36f, p.unknown)
        }
        val start = kotlin.math.ceil(heading - HudLayout.TAPE_HALF_DEG).toInt()
        val end = kotlin.math.floor(heading + HudLayout.TAPE_HALF_DEG).toInt()
        for (d in start..end) {
            val b = ((d % 360) + 360) % 360
            if (b % 10 != 0) continue
            val x = tapeCx + ((d - heading) * HudLayout.TAPE_PX_PER_DEG).toFloat()
            val major = b % 90 == 0
            drawLine(p.fg, Offset(x, if (major) 38f else 41f), Offset(x, 45f), 2f)
            if (major && abs(x - tapeCx) > w / 2 + 22) {
                val c = when (b) { 0 -> "N"; 90 -> "E"; 180 -> "S"; else -> "W" }
                val cw = text.width(c, 16f)
                txt(fc, Region.TAPE, c, 16f, (x - cw / 2).coerceIn(201f, 419f - cw), 36f, p.fg)
            }
        }
        for (c in st.tape.carets) {
            val delta = HudGeo.wrap180(c.bearing_deg - heading)
            val col = caretColor(c.style, p)
            if (abs(delta) <= HudLayout.TAPE_HALF_DEG) {
                caret(tapeCx + (delta * HudLayout.TAPE_PX_PER_DEG).toFloat(), 47f, true, col)
            } else {
                clamp(Offset(if (delta < 0) 206f else 414f, 52f), delta < 0, col)
            }
        }
    }

    /** Conformal caret band y232–248, |Δ|≤11°, hidden at yaw rate >60°/s or heading unc >10° (C103). */
    private fun DrawScope.caretBand(st: HudState, heading: Double, live: Live, p: Palette) {
        if (st.operator.heading_unc_deg > HudLayout.CARET_BAND_MAX_UNC_DEG || abs(live.yawRateDps) > HudLayout.CARET_BAND_MAX_YAW_RATE) return
        for (c in st.tape.carets) {
            val d = HudGeo.wrap180(c.bearing_deg - heading)
            if (abs(d) > HudLayout.CARET_BAND_MAX_DEG) continue
            caret(320f + (d * HudLayout.PX_PER_DEG).toFloat(), 246f, false, caretColor(c.style, p), 12f)
        }
    }

    // ------------------------------------------------------------------ drone inset
    private val greenMatrix = ColorMatrix(floatArrayOf(
        0.0425f, 0.143f, 0.0144f, 0f, 0f,
        0.2126f, 0.7152f, 0.0722f, 0f, 0f,
        0.085f, 0.286f, 0.0289f, 0f, 0f,
        0f, 0f, 0f, 1f, 0f,
    ))

    private fun DrawScope.inset(fc: FrameContent, i: InsetView, live: Live, p: Palette, night: Boolean) {
        val b = Region.INSET.box
        live.insetFrame?.let { img ->
            drawImage(
                img, srcOffset = androidx.compose.ui.unit.IntOffset.Zero,
                srcSize = androidx.compose.ui.unit.IntSize(img.width, img.height),
                dstOffset = androidx.compose.ui.unit.IntOffset(b.x0 + 2, b.y0 + 2),
                dstSize = androidx.compose.ui.unit.IntSize(b.w - 4, b.h - 4),
                alpha = if (night) 0.5f else 1f,
                colorFilter = if (night) ColorFilter.colorMatrix(greenMatrix) else null,
            )
        }
        drawRect(p.friend, Offset(b.x0 + 1f, b.y0 + 1f), Size(b.w - 2f, b.h - 2f), style = stroke())
        for (bx in i.boxes) {
            val x = b.x0 + 2 + (bx.bbox_norm[0] * (b.w - 4)).toFloat()
            val y = b.y0 + 2 + (bx.bbox_norm[1] * (b.h - 4)).toFloat()
            val w = max(6f, (bx.bbox_norm[2] * (b.w - 4)).toFloat())
            val h = max(6f, (bx.bbox_norm[3] * (b.h - 4)).toFloat())
            drawRect(p.unknown, Offset(x, y), Size(w, h), style = stroke())
            val aw = text.width(bx.alias, 16f)
            val ax = (x).coerceIn(b.x0 + 4f, b.x1 - 4f - aw)
            val ab = if (y - 3 - 12 > b.y0 + 3) y - 3 else (y + h + 15).coerceAtMost(b.y1 - 4f)
            txt(fc, Region.INSET, bx.alias, 16f, ax, ab, p.unknown)
        }
        val age = i.frame_age_ms + live.sinceStateMs
        val frozen = age > HudLayout.FRAME_FROZEN_MS
        val lb = text.fitTail(i.label, 16f, 150f)
        val w = txt(fc, Region.INSET_LABEL, lb, 16f, 440f, 164f, if (frozen) p.unknown else p.fg)
        if (frozen) slash(440f + w + 10, 151f, 165f, p.unknown)
        fc.insetRef = i.stream
    }

    // ------------------------------------------------------------------ drone chips
    private fun DrawScope.chips(fc: FrameContent, assets: List<AssetChip>, p: Palette) {
        val shown = if (assets.size <= 2) assets else assets.take(1)
        shown.forEachIndexed { k, a ->
            val base = 184f + 17f * k
            val col = if (a.link != LinkState.OK || a.battery_pct < 25) p.unknown else p.friend
            if (a.link == LinkState.LOST) {
                var x = 440f + txt(fc, Region.CHIPS, "${a.chip} LINK", 16f, 440f, base, col)
                cross(Offset(x + 8, base - 6), 10f, col)
                x += 18
                val tail = a.dll_countdown_s?.let { s -> "${a.mode_label} ${s.toInt() / 60}:${(s.toInt() % 60).toString().padStart(2, '0')}" } ?: a.mode_label
                txt(fc, Region.CHIPS, text.fitTail(tail, 16f, 610f - x), 16f, x, base, col)
            } else {
                val s = "${a.chip} ${a.mode_label} ${a.battery_pct.toInt()}%"
                txt(fc, Region.CHIPS, text.fitTail(s, 16f, 170f), 16f, 440f, base, col)
            }
        }
        if (assets.size > 2) txt(fc, Region.CHIPS, "+${assets.size - 1} D", 16f, 440f, 201f, p.friend)
    }

    // ------------------------------------------------------------------ banner / card / toasts
    private val bx = 96f

    private fun DrawScope.border(color: Color) {
        val b = Region.BANNER.box
        drawRect(color, Offset(b.x0 + 1f, b.y0 + 1f), Size(b.w - 2f, b.h - 2f), style = stroke())
    }

    /** A one-line banner (toast, undo, COMPANION LOST): tier glyph + 28 px, or 20 px if it does not fit. */
    private fun DrawScope.bannerLine(fc: FrameContent, tier: Tier, s: String, p: Palette, sub: String? = null, sub2: String? = null) {
        val col = p.tier(tier)
        border(col)
        tier(tier, Offset(76f, 346f), col)
        val px = if (text.width(s, 28f) <= HudLayout.ROW1_MAX) 28f else 20f
        txt(fc, Region.BANNER, text.fitTail(s, px, HudLayout.ROW3_MAX), px, bx, if (px == 28f) 356f else 352f, if (tier == Tier.CAUTION) col else p.fg)
        sub?.let { txt(fc, Region.BANNER, text.fitTail(it, 20f, HudLayout.ROW3_MAX), 20f, bx, 380f, p.fg) }
        sub2?.let { txt(fc, Region.BANNER, text.fitTail(it, 20f, HudLayout.ROW3_MAX), 20f, bx, 404f, p.fg) }
    }

    private fun liveToast(st: HudState, since: Long) = st.toast?.takeIf { it.until_in_ms - since > 0 }

    /** A live WARNING toast always takes the banner (hud.md §5: nothing hides a WARNING), over an open card too (R2-8). */
    private fun warningToast(st: HudState, since: Long) = liveToast(st, since)?.takeIf { it.tier == Tier.WARNING }

    /** A card awaiting confirmation is never displaced by a non-WARNING toast; those go to the toast slot (GLS-1). */
    private fun confirmable(c: ProposalView?) = c != null && (c.state == ProposalState.AWAIT_CONFIRM || c.state == ProposalState.LOCKOUT)

    /** The open card is on screen (not covered by a WARNING toast): only then the confirm hint and toast slot apply. */
    private fun cardOpen(st: HudState, since: Long) = confirmable(st.proposal) && warningToast(st, since) == null

    private fun DrawScope.bannerArea(fc: FrameContent, st: HudState, heading: Double, live: Live, p: Palette) {
        val since = live.sinceStateMs
        val toast = liveToast(st, since)
        val undo = st.undo?.takeIf { it.until_in_ms - since > 0 }
        val card = st.proposal
        when {
            !live.connected -> {
                val ago = "last update ${since / 1000}s ago"
                if (live.linkNote == null) bannerLine(fc, Tier.CAUTION, "COMPANION LOST — LOCAL ONLY", p, ago)
                else bannerLine(fc, Tier.CAUTION, "COMPANION LOST — LOCAL ONLY", p, live.linkNote, ago)   // why first (GLS-4)
            }
            cardOpen(st, since) -> card(fc, card!!, since, p)
            toast != null -> bannerLine(fc, toast.tier, toast.text, p)   // a WARNING over an open card: the card stays held
            card != null -> card(fc, card, since, p)
            undo != null -> {
                val s = "${ceil((undo.until_in_ms - since) / 1000.0).toInt()}s"
                bannerLine(fc, Tier.ADVISORY, "DISMISSED · slide back to undo", p, "undo window $s")
            }
            st.alert != null -> alert(fc, st, st.alert, heading, since, p)
        }
    }

    private fun DrawScope.alert(fc: FrameContent, st: HudState, a: AlertView, heading: Double, since: Long, p: Palette) {
        val col = p.tier(a.tier)
        val now = st.ts_ms + since
        val flashing = now < a.flash_until_ms
        val phaseOn = ((now - a.shown_since_ms) / 250) % 2 == 0L
        if (!flashing || phaseOn) border(col)
        tier(a.tier, Offset(76f, 346f), col)
        val row1 = HudGeo.bannerRow1(a.label, a.bearing_deg, a.range_m, a.ce_m, heading)
        txt(fc, Region.BANNER, text.fitTail(row1, 28f, HudLayout.ROW1_MAX), 28f, bx, 356f, p.fg)
        // +N queue at the right end of row 2 (≤400 px together, C102).
        val qw = queueMark(fc, a.queue, bx + HudLayout.ROW2_MAX, 380f, p)
        txt(fc, Region.BANNER, text.fitTail(a.row2, 20f, HudLayout.ROW2_MAX - qw), 20f, bx, 380f, p.fg)
        txt(fc, Region.BANNER, text.fitTail(a.row3, 20f, HudLayout.ROW3_MAX), 20f, bx, 404f, p.fg)
        fc.alertRef = a.alert_id
    }

    /** `+N` and its tier glyphs (20 px), right-aligned at [right]; returns the width taken plus a 12 px gap, or 0. */
    private fun DrawScope.queueMark(fc: FrameContent, q: Queue?, right: Float, baseline: Float, p: Palette): Float {
        if (q == null || q.count <= 0) return 0f
        val tiers = buildList {
            if (q.caution > 0) add(Tier.CAUTION)
            if (q.warning > 0) add(Tier.WARNING)
            if (q.advisory > 0) add(Tier.ADVISORY)
        }
        val qs = "+${q.count}"
        val gw = 18f * tiers.size
        val qw = text.width(qs, 20f) + 4 + gw
        val qx = right - qw
        txt(fc, Region.BANNER, qs, 20f, qx, baseline, p.fg)
        tiers.forEachIndexed { k, t -> tier(t, Offset(qx + qw - gw + 9 + 18f * k, baseline - 7f), p.tier(t), 14f) }
        return qw + 12
    }

    private fun DrawScope.card(fc: FrameContent, c: ProposalView, since: Long, p: Palette) {
        border(p.fg)
        val x = 72f
        val callsign = c.rows[0].substringBefore(" →").trim()
        val (header, hcol) = when (c.state) {
            ProposalState.AWAIT_CONFIRM, ProposalState.LOCKOUT -> "CONFIRM TASK" to p.fg
            ProposalState.SENT -> (c.eta_s?.let { "SENT · ${etaLabel(max(0L, it - since / 1000))}" } ?: "SENT · $callsign") to p.fg
            ProposalState.ACKED -> "ACK $callsign" to p.ok
            ProposalState.NO_ACK -> "NO ACK — link" to p.unknown
            ProposalState.NOT_SENT_TIMEOUT -> "NOT SENT — timed out" to p.unknown
            ProposalState.CANCELLED -> "CANCELLED" to p.fg
        }
        // Header row: header text, then the +N queue (BACKLOG #8), then the countdown bar while it awaits.
        var right = 572f
        if (confirmable(c)) {
            val rem = max(0L, c.expires_in_ms - since)
            val secs = "${ceil(rem / 1000.0).toInt()}s"
            val sw = text.width(secs, 20f)
            val sx = 572f - sw
            txt(fc, Region.BANNER, secs, 20f, sx, 354f, p.fg)
            bar(sx - 128f, 338f, 120f, 18f, rem.toFloat() / HudLayout.CARD_TTL_MS, p.fg)
            right = sx - 140f
        }
        val qw = queueMark(fc, c.queue, right, 354f, p)
        txt(fc, Region.BANNER, text.fitTail(header, 28f, right - qw - x), 28f, x, 356f, hcol)
        txt(fc, Region.BANNER, text.fitTail(c.rows[0], 20f, HudLayout.CARD_ROW_MAX), 20f, x, 380f, p.fg)
        txt(fc, Region.BANNER, text.fitTail(c.rows[1], 20f, HudLayout.CARD_ROW_MAX), 20f, x, 404f, p.fg)
        fc.cardRef = c.proposal_id
    }

    // ------------------------------------------------------------------ voice row / transcript / confirm hint
    private fun DrawScope.voiceRow(fc: FrameContent, state: VoiceState, rec: Boolean, p: Palette, micError: Boolean = false) {
        val (label, col) = if (micError && state != VoiceState.OFFLINE) "MIC ERR" to p.unknown else when (state) {
            VoiceState.IDLE, VoiceState.AWAIT_CONFIRM -> "READY" to p.fg
            VoiceState.LISTENING -> "LISTENING" to p.ok
            VoiceState.PROCESSING -> "PROCESSING" to p.fg
            VoiceState.SAY_AGAIN -> "SAY AGAIN" to p.unknown
            VoiceState.MUTED -> "MUTED" to p.fg
            VoiceState.OFFLINE -> "VOICE OFFLINE" to p.unknown
        }
        voice(state, Offset(39f, 445f), col)
        txt(fc, Region.VOICE, label, 16f, 52f, 451f, col)
        if (rec) txt(fc, Region.VOICE, "REC", 16f, 215f, 451f, p.fg)
    }

    private fun DrawScope.bottomRow(fc: FrameContent, st: HudState, live: Live, p: Palette) {
        val c = st.proposal
        // The toast slot: a toast raised while a card awaits confirmation (TOO LOUD · TAP TO CONFIRM, NO ALERT …).
        val open = cardOpen(st, live.sinceStateMs)
        val slotToast = liveToast(st, live.sinceStateMs)?.takeIf { live.connected && open }
        if (live.connected && st.voice.state == VoiceState.AWAIT_CONFIRM && open) {
            hintRing(Offset(39f, 445f), p.fg)
            if (slotToast != null) {
                txt(fc, Region.HINT, text.fitTail(slotToast.text, 16f, 555f), 16f, 52f, 451f, p.tier(slotToast.tier))
            } else {
                val s = if (c!!.state == ProposalState.LOCKOUT || c.lockout_in_ms - live.sinceStateMs > 0) "…" else confirmHint(c.confirm_with)
                txt(fc, Region.HINT, text.fitTail(s, 16f, 555f), 16f, 52f, 451f, p.fg)
            }
            live.holdProgress?.let { progressRing(Offset(596f, 445f), 10f, it, p.ok) }
            return
        }
        voiceRow(fc, if (live.connected) st.voice.state else VoiceState.OFFLINE, st.status.rec, p, live.micError != null)
        if (slotToast != null) {
            txt(fc, Region.TRANSCRIPT, text.fitTail(slotToast.text, 16f, 340f), 16f, 260f, 451f, p.tier(slotToast.tier))
            return
        }
        val partial = st.voice.partial
        val heard = st.voice.last_heard?.takeIf { live.sinceStateMs < HudLayout.TRANSCRIPT_FADE_MS }
        val t = partial ?: heard
        if (t != null) {
            val alpha = if (partial != null) 1f else (1f - live.sinceStateMs.toFloat() / HudLayout.TRANSCRIPT_FADE_MS).coerceIn(0.3f, 1f)
            txt(fc, Region.TRANSCRIPT, text.fitHead(t, 16f, 340f), 16f, 260f, 451f, p.fg, alpha)
        } else if (st.quiet) {
            txt(fc, Region.TRANSCRIPT, "QUIET · banners held", 16f, 260f, 451f, p.fg, 0.7f)
        }
    }

    companion object {
        /** `ETA 45 s` under a minute, else whole minutes (`ETA 2 min`, hud.md §6). */
        fun etaLabel(s: Long): String = if (s < 60) "ETA $s s" else "ETA ${(s + 30) / 60} min"

        fun confirmHint(with: List<ConfirmWith>): String = buildList {
            if (ConfirmWith.VOICE in with) add("say CONFIRM / CANCEL")
            if (ConfirmWith.TOUCH_TEMPLE in with) add("hold 2 fingers")
            if (ConfirmWith.TOUCH_COMPANION in with) add("hold on phone")
        }.joinToString(" · ").ifEmpty { "say CANCEL" }
    }
}
