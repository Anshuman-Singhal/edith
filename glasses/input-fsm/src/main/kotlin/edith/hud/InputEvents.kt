package edith.hud

import kotlinx.serialization.Serializable

/** `input.event` (interfaces §3, schemas/v1). Lives beside [edith.app.core.InputFsm] so the selftest can replay raw logs without hud-core (C74). */
@Serializable enum class InputKind {
    tap, double_tap, triple_tap, slide_fwd, slide_back, slide_up, slide_down, ptt_down, ptt_up,
    two_finger_hold, back, bt_ptt_down, bt_ptt_up,
}

@Serializable data class InputCtx(val proposal_id: String? = null, val alert_id: String? = null)

@Serializable data class InputEvent(
    val kind: InputKind, val gesture_seq: Long, val pointer_count: Int,
    val held_ms: Long? = null, val duration_ms: Long? = null, val ctx: InputCtx? = null,
)
