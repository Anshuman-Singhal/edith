package edith.hud

/**
 * hud.event emission (C48, C105, C101). Driven only from the draw pass: [onFrameDrawn] is called
 * with what a frame actually contained, never on message receipt.
 *
 * - `card_shown{ref}` once per proposal, on the first drawn frame containing the card; re-emitted
 *   after [onReconnect] while still visible; `card_cleared` when it is no longer drawn.
 * - `alert_shown` / `alert_cleared` follow the same rule, so a card covering the banner yields
 *   `alert_cleared` then `card_shown`, and closing it yields `card_cleared` then `alert_shown`.
 * - `inset_open` / `inset_close` with ref = stream.
 */
class HudEventEmitter(private val nowMs: () -> Long, private val send: (HudEvent) -> Unit) {
    private var card: String? = null
    private var alert: String? = null
    private var inset: String? = null

    fun onFrameDrawn(fc: FrameContent) {
        // Clears first (alert_cleared before card_shown; card_cleared before alert_shown).
        alert?.let { if (it != fc.alertRef) { emit(HudEventKind.ALERT_CLEARED, it); alert = null } }
        card?.let { if (it != fc.cardRef) { emit(HudEventKind.CARD_CLEARED, it); card = null } }
        inset?.let { if (it != fc.insetRef) { emit(HudEventKind.INSET_CLOSE, it); inset = null } }
        fc.cardRef?.let { if (card != it) { card = it; emit(HudEventKind.CARD_SHOWN, it) } }
        fc.alertRef?.let { if (alert != it) { alert = it; emit(HudEventKind.ALERT_SHOWN, it) } }
        fc.insetRef?.let { if (inset != it) { inset = it; emit(HudEventKind.INSET_OPEN, it) } }
    }

    /** After a reconnect the companion has lost our state: re-emit for whatever is still visible. */
    fun onReconnect() { card = null; alert = null; inset = null }

    private fun emit(kind: HudEventKind, ref: String) = send(HudEvent(kind, ref, nowMs()))
}
