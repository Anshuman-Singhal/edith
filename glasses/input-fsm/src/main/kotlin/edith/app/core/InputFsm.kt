package edith.app.core

import edith.hud.InputCtx
import edith.hud.InputEvent
import edith.hud.InputKind
import kotlin.math.abs
import kotlin.math.hypot

/** Raw pointer actions, as `MotionEvent.actionMasked` (mapped in HudActivity). */
enum class TouchAction { DOWN, POINTER_DOWN, MOVE, POINTER_UP, UP, CANCEL }

/** One raw pointer event. [tMs] is the event's own time (`MotionEvent.eventTime`, uptime ms). */
data class Touch(val action: TouchAction, val tMs: Long, val pointerCount: Int, val x: Float = 0f, val y: Float = 0f)

enum class PttMode(val wire: String) {
    HOLD("hold"), TOGGLE("toggle"), BT_KEY("bt_key");
    companion object { fun of(s: String?): PttMode = entries.firstOrNull { it.wire == s?.lowercase() } ?: HOLD }
}

/** What the FSM asks the session to do, in order. */
sealed interface Out {
    data class Input(val event: InputEvent) : Out
    /** Open the mic into the pre-roll ring; frames before [fromMs] (uptime) are not kept. */
    data class MicArm(val fromMs: Long) : Out
    /** Discard the ring and release the mic; nothing is uploaded. */
    data object MicRelease : Out
    /** Start a voice session: flush the ring (`preroll: true`) and then stream live frames. */
    data class PttOpen(val trigger: String) : Out
    /** End the voice session; [reason] goes into `voice.session.stop` ([InputFsm.submits] says whether it is ASR'd). */
    data class PttClose(val trigger: String, val reason: String) : Out
}

/**
 * Timing knobs (hud.md §7, C46, C106, C109). Every value is overridable by an intent extra
 * (AppConfig) because the device behaviour is UNVERIFIED until T6/T7.
 */
data class FsmConfig(
    val pttMode: PttMode = PttMode.HOLD,
    /** PTT opens after a single pointer stays below [slopPx] for this long. */
    val holdMs: Long = 300,
    /** Taps share one gesture_seq only when each DOWN follows the previous UP within this. */
    val tapGapMs: Long = 300,
    /** Toggle fallback: a single tap is confirmed after this long with no second tap. */
    val toggleDecisionMs: Long = 450,
    val toggleCapMs: Long = 8000,
    /** Hold and BT PTT sessions are closed (reason `cap`) this long after they open, like the toggle (GLS-3). */
    val maxPressMs: Long = 8000,
    /** A BT DOWN this long after an unanswered DOWN means the key-up was lost (GLS-3). */
    val btStaleMs: Long = 1000,
    /** System touch slop (ViewConfiguration.scaledTouchSlop on the device). */
    val slopPx: Float = 8f,
    /** Slide fwd/back follow the system "natural mode" (T6); true swaps them. */
    val slideInvertX: Boolean = false,
    /** Two-finger contacts shorter than this are not reported (two-finger taps). */
    val twoFingerMinMs: Long = 250,
    /** False when taps/slides come from the vendor classifier instead (input_source=sdk). */
    val classifyTaps: Boolean = true,
    /** False on an X-only temple pad: slide_up/down come from the vendor classifier, raw y is ignored (GLS-10). */
    val rawVerticalSlides: Boolean = true,
    /** BT HID PTT keycodes (KeyEvent.KEYCODE_*): HEADSETHOOK, MEDIA_PLAY_PAUSE, MEDIA_PLAY, MEDIA_PAUSE, F9. */
    val btKeys: Set<Int> = setOf(79, 85, 126, 127, 139),
) {
    companion object {
        /** `slide_axes` → [rawVerticalSlides]: `x` no, `xy` yes, `auto` unless the temple pad reports X only (GLS-10). */
        fun rawVertical(slideAxes: String, xOnlyPad: Boolean): Boolean = when (slideAxes) { "x" -> false; "xy" -> true; else -> !xOnlyPad }
    }
}

/**
 * Raw-event input state machine (C46, C47, C101, C106; hud.md §7). Fed from
 * `HudActivity.dispatchTouchEvent` before anything else, plus [onTick] every ~20 ms.
 * Durations (`held_ms`, `duration_ms`) are differences of raw event times; clocks are never
 * compared with the companion. [ctx] returns what is on screen (the last drawn frame) and is
 * captured at the first DOWN of a gesture.
 */
class InputFsm(var cfg: FsmConfig = FsmConfig(), private val ctx: () -> InputCtx = { InputCtx() }) {
    private class G(val downT: Long, val x0: Float, val y0: Float, val seq: Long, val ctx: InputCtx) {
        var x = x0; var y = y0
        var maxPointers = 1
        var moved = false
        var ptt = false
        var pttAt = 0L
        var cancelled = false
        var twoStart: Long? = null
        var twoDone = false
    }

    private var g: G? = null
    private var seqCounter = 0L
    private var seq = 0L
    private var tapCount = 0
    private var lastTapUp = Long.MIN_VALUE / 2
    // toggle fallback
    private var pendingDecisionAt: Long? = null
    private var pendingTap: G? = null
    private var toggled: G? = null
    private var toggledAt = 0L
    // BT HID key
    private var btDown: Long? = null
    private var btSeq = 0L
    private var ignoreUntil = Long.MIN_VALUE

    val pttOpen: Boolean get() = g?.ptt == true || toggled != null || btDown != null

    /** Two-finger progress 0..1 for the ring (hud.md §6), or null when no two-finger hold is in progress. */
    fun holdProgress(nowMs: Long, confirmMs: Long = 1000): Float? {
        val s = g?.takeIf { !it.twoDone }?.twoStart ?: return null
        return ((nowMs - s).toFloat() / confirmMs).coerceIn(0f, 1f)
    }

    /** Input is ignored within 300 ms of a wear-state change (hud.md §7). */
    fun onWearChange(tMs: Long): List<Out> { ignoreUntil = tMs + 300; return abort(tMs, "wear") }

    fun onTouch(t: Touch): List<Out> {
        val out = mutableListOf<Out>()
        if (t.tMs < ignoreUntil) return out
        checkHold(t.tMs, out)
        when (t.action) {
            TouchAction.DOWN -> down(t, out)
            TouchAction.POINTER_DOWN -> pointerDown(t, out)
            TouchAction.MOVE -> move(t, out)
            TouchAction.POINTER_UP -> pointerUp(t, out)
            TouchAction.UP -> up(t, out)
            TouchAction.CANCEL -> out += abort(t.tMs, "cancel")
        }
        return out
    }

    fun onTick(nowMs: Long): List<Out> {
        val out = mutableListOf<Out>()
        checkHold(nowMs, out)
        val due = pendingDecisionAt
        if (due != null && nowMs >= due && g == null) {
            val tap = pendingTap!!
            pendingDecisionAt = null; pendingTap = null
            toggled = tap; toggledAt = nowMs
            out += input(InputKind.ptt_down, tap.seq, 1, heldMs = nowMs - tap.downT, ctx = tap.ctx)
            out += Out.PttOpen("ptt")
        }
        toggled?.let { if (nowMs - toggledAt >= cfg.toggleCapMs) closeToggle(it, "cap", out) }
        g?.takeIf { it.ptt && nowMs - it.pttAt >= cfg.maxPressMs }?.let { cur ->   // the rest of the press is dead
            cur.ptt = false; cur.cancelled = true; tapCount = 0
            out += Out.PttClose("ptt", "cap"); out += input(InputKind.ptt_up, cur.seq, 1)
        }
        btDown?.takeIf { nowMs - it >= cfg.maxPressMs }?.let { closeBt("cap", out) }
        return out
    }

    /** BT HID key. [downTimeMs] = KeyEvent.downTime; held_ms = DOWN→emit (C101). */
    fun onKey(down: Boolean, keyCode: Int, repeat: Int, downTimeMs: Long, nowMs: Long): List<Out> {
        val out = mutableListOf<Out>()
        if (keyCode !in cfg.btKeys) return out
        if (down) {
            if (repeat > 0) return out
            val stale = btDown
            if (stale != null) { if (downTimeMs - stale < cfg.btStaleMs) return out; closeBt("key_lost", out) }
            if (g?.ptt == true || toggled != null) return out
            btDown = downTimeMs; btSeq = ++seqCounter
            out += Out.MicArm(downTimeMs)
            out += input(InputKind.bt_ptt_down, btSeq, 0, heldMs = (nowMs - downTimeMs).coerceAtLeast(0), ctx = ctx())
            out += Out.PttOpen("bt_ptt")
        } else if (btDown != null) {
            closeBt("key_up", out)
        }
        return out
    }

    private fun closeBt(reason: String, out: MutableList<Out>) {
        btDown = null
        out += Out.PttClose("bt_ptt", reason)
        out += input(InputKind.bt_ptt_up, btSeq, 0)
    }

    /** A vendor-classified gesture (input_source=sdk), already mapped to a wire kind. */
    fun onClassified(kind: InputKind, tMs: Long): List<Out> {
        val out = mutableListOf<Out>()
        val cur = g
        if (kind.name.startsWith("slide") && cur != null && cur.ptt) {
            cur.ptt = false; cur.cancelled = true
            out += Out.PttClose("ptt", "slide"); out += input(InputKind.ptt_up, cur.seq, 1)
        }
        val tapLike = kind == InputKind.tap || kind == InputKind.double_tap || kind == InputKind.triple_tap
        if (tapLike) {
            if (tMs - lastTapUp > 600 || kind == InputKind.tap) seq = ++seqCounter
            lastTapUp = tMs
        } else {
            seq = ++seqCounter
        }
        out += input(kind, seq, 1)
        return out
    }

    // ------------------------------------------------------------------ raw handlers

    private fun down(t: Touch, out: MutableList<Out>) {
        g?.let { out += abort(t.tMs, "redown") }
        val continuing = tapCount > 0 && t.tMs - lastTapUp <= cfg.tapGapMs
        if (!continuing) { seq = ++seqCounter; tapCount = 0 }
        pendingDecisionAt = null; pendingTap = null   // a second DOWN ends a toggle decision
        g = G(t.tMs, t.x, t.y, seq, ctx())
        if (btDown == null && toggled == null) out += Out.MicArm(t.tMs)
    }

    private fun pointerDown(t: Touch, out: MutableList<Out>) {
        val cur = g ?: return
        cur.maxPointers = maxOf(cur.maxPointers, t.pointerCount)
        if (t.pointerCount >= 2 && cur.twoStart == null) {
            cur.twoStart = t.tMs
            if (cur.ptt) {
                cur.ptt = false; cur.cancelled = true; tapCount = 0   // a voice press never becomes a two-finger confirm (GLS-6)
                out += Out.PttClose("ptt", "second_pointer")
                out += input(InputKind.ptt_up, cur.seq, t.pointerCount)
            } else if (btDown == null && toggled == null) {
                out += Out.MicRelease
            }
        }
    }

    private fun move(t: Touch, out: MutableList<Out>) {
        val cur = g ?: return
        cur.x = t.x; cur.y = t.y
        cur.maxPointers = maxOf(cur.maxPointers, t.pointerCount)
        if (!cur.moved && !cur.ptt && cur.twoStart == null && hypot(t.x - cur.x0, t.y - cur.y0) > cfg.slopPx) {
            cur.moved = true
            if (btDown == null && toggled == null) out += Out.MicRelease
        }
    }

    private fun pointerUp(t: Touch, out: MutableList<Out>) {
        val cur = g ?: return
        if (!cur.cancelled && cur.twoStart != null && !cur.twoDone && t.pointerCount - 1 < 2) endTwo(cur, t.tMs, out)
    }

    private fun up(t: Touch, out: MutableList<Out>) {
        val cur = g ?: return
        g = null
        cur.x = t.x; cur.y = t.y
        when {
            cur.cancelled -> {}
            cur.twoStart != null -> if (!cur.twoDone) endTwo(cur, t.tMs, out)
            // A tick that ran before this queued UP (UI stall) opened PTT: by the UP's own time it is a tap (GLS-2, GLS-5).
            cur.ptt && t.tMs - cur.downT < cfg.holdMs -> {
                out += Out.PttClose("ptt", "early_up")
                out += input(InputKind.ptt_up, cur.seq, 1)
                tap(cur, t.tMs, out, toggleDecision = false)
            }
            cur.ptt -> {
                tapCount = 0
                out += Out.PttClose("ptt", "up")
                out += input(InputKind.ptt_up, cur.seq, 1)
            }
            cur.moved || hypot(t.x - cur.x0, t.y - cur.y0) > cfg.slopPx -> {
                tapCount = 0
                val kind = slideKind(t.x - cur.x0, t.y - cur.y0)
                if (cfg.classifyTaps && (cfg.rawVerticalSlides || kind == InputKind.slide_fwd || kind == InputKind.slide_back)) out += input(kind, cur.seq, 1)
                if (!cur.moved && btDown == null && toggled == null) out += Out.MicRelease
            }
            else -> tap(cur, t.tMs, out)
        }
    }

    /** Every input goes out before the mic is released, so STOP never waits on AudioRecord (GLS-5). */
    private fun tap(cur: G, tUp: Long, out: MutableList<Out>, toggleDecision: Boolean = true) {
        val closedToggle = toggled?.let { closeToggle(it, "up", out); true } ?: false   // a tap ends a toggle press
        tapCount++
        lastTapUp = tUp
        if (!cfg.classifyTaps) { out += Out.MicRelease; return }
        when (tapCount) {
            1 -> {
                out += input(InputKind.tap, cur.seq, 1)
                if (cfg.pttMode == PttMode.TOGGLE && toggleDecision && !closedToggle) {
                    pendingDecisionAt = tUp + cfg.toggleDecisionMs; pendingTap = cur   // ring kept (C109)
                } else if (!closedToggle) {
                    out += Out.MicRelease
                }
            }
            2 -> { out += input(InputKind.double_tap, cur.seq, 1); out += Out.MicRelease }
            else -> {
                out += input(InputKind.triple_tap, cur.seq, 1)   // STOP: at once, no window
                out += Out.MicRelease
                tapCount = 0; lastTapUp = Long.MIN_VALUE / 2
            }
        }
    }

    private fun endTwo(cur: G, tEnd: Long, out: MutableList<Out>) {
        cur.twoDone = true
        val dur = tEnd - cur.twoStart!!
        tapCount = 0
        if (dur >= cfg.twoFingerMinMs) out += input(InputKind.two_finger_hold, cur.seq, 2, durationMs = dur, ctx = cur.ctx)
    }

    private fun checkHold(now: Long, out: MutableList<Out>) {
        val cur = g ?: return
        if (cur.ptt || cur.moved || cur.cancelled || cur.twoStart != null || cur.maxPointers > 1) return
        if (btDown != null || toggled != null) return
        if (now - cur.downT < cfg.holdMs) return
        cur.ptt = true; cur.pttAt = now
        out += input(InputKind.ptt_down, cur.seq, 1, heldMs = now - cur.downT, ctx = cur.ctx)
        out += Out.PttOpen("ptt")
    }

    private fun closeToggle(tg: G, reason: String, out: MutableList<Out>) {
        toggled = null
        out += Out.PttClose("ptt", reason)
        out += input(InputKind.ptt_up, tg.seq, 1)
    }

    private fun abort(tMs: Long, reason: String): List<Out> {
        val out = mutableListOf<Out>()
        val cur = g
        g = null
        if (cur != null) {
            if (cur.ptt) { out += Out.PttClose("ptt", reason); out += input(InputKind.ptt_up, cur.seq, 1) }
            else if (btDown == null && toggled == null) out += Out.MicRelease
        }
        pendingDecisionAt = null; pendingTap = null
        tapCount = 0
        return out
    }

    /** Release everything (activity pause): open sessions are closed, the mic is released. */
    fun reset(reason: String): List<Out> {
        val out = abort(0, reason).toMutableList()
        toggled?.let { closeToggle(it, reason, out) }
        if (btDown != null) closeBt(reason, out)
        if (out.none { it is Out.MicRelease }) out += Out.MicRelease
        return out
    }

    private fun slideKind(dx: Float, dy: Float): InputKind = if (abs(dx) >= abs(dy)) {
        if ((dx > 0) != cfg.slideInvertX) InputKind.slide_fwd else InputKind.slide_back
    } else if (dy > 0) InputKind.slide_down else InputKind.slide_up

    companion object {
        /** `voice.session.stop.reason` values that end a press normally: the utterance is ASR'd. Every other reason aborts it (GLS-2). */
        val SUBMIT_REASONS = setOf("up", "key_up", "cap")
        fun submits(reason: String): Boolean = reason in SUBMIT_REASONS
    }

    private fun input(kind: InputKind, seq: Long, pointers: Int, heldMs: Long? = null, durationMs: Long? = null, ctx: InputCtx? = null) =
        Out.Input(InputEvent(kind = kind, gesture_seq = seq, pointer_count = pointers, held_ms = heldMs, duration_ms = durationMs, ctx = ctx))
}
