package edith.hud

import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Canvas
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.drawscope.CanvasDrawScope
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.LayoutDirection
import java.io.File

val repoRoot: File = File(System.getProperty("edith.repoRoot") ?: "../..").canonicalFile

/** One golden: a HudState (or null = never connected) plus the glasses-local live inputs. */
data class Golden(val name: String, val state: HudState?, val live: Live = Live(), val persistent: Boolean = false)

object GoldenStates {
    private val dir = File(repoRoot, "companion/tests/hud/golden")
    fun companion(n: String): HudState = HudState.parse(File(dir, "$n.json").readText())
    fun fixture(n: String): HudState = HudState.parse(File(repoRoot, "schemas/fixtures/valid/HudState/$n.json").readText())

    /** Synthetic 320×240 drone frame (grey fields, a road, a vehicle) so the inset reads as video. */
    val frame: ImageBitmap by lazy {
        val img = ImageBitmap(320, 240)
        CanvasDrawScope().draw(Density(1f), LayoutDirection.Ltr, Canvas(img), Size(320f, 240f)) {
            drawRect(Brush.verticalGradient(listOf(Color(0xFF3C4A3C), Color(0xFF5A6650))))
            for (k in 0 until 6) drawRect(Color(0xFF4A5A44 + k * 0x030303), Offset(k * 56f - 10, 0f), Size(40f, 240f), alpha = 0.5f)
            drawLine(Color(0xFF8A8A84), Offset(40f, 240f), Offset(250f, 0f), 18f)
            drawRect(Color(0xFF202428), Offset(176f, 70f), Size(26f, 14f))
            drawRect(Color(0xFF2A2E34), Offset(60f, 150f), Size(30f, 22f))
        }
        img
    }

    private val inset = Live(insetFrame = frame)

    private fun AlertView.noBearing(label: String, tier: Tier, row2: String, row3: String) =
        copy(label = label, tier = tier, bearing_deg = null, range_m = null, ce_m = null, row2 = row2, row3 = row3,
            gesture_dismiss = tier != Tier.WARNING)

    fun all(): List<Golden> {
        val idle = companion("01_idle_landed")
        val caution = companion("02_caution_vehicle_inset")
        val warning = companion("03_warning_contact_close")
        val card = companion("06_card_open_caution_queued")
        val p = card.proposal!!
        return listOf(
            Golden("01_idle", idle, persistent = true),
            Golden("02_caution_vehicle_inset", caution, inset),
            Golden("03_warning_contact_close", warning, inset),
            Golden("04_advisory_task", idle.copy(alert = caution.alert!!.noBearing("D1 TASK", Tier.ADVISORY, "SEARCH · COMPLETE", "say DISMISS"))),
            Golden("05_flood_5_new", companion("04_flood_5_new")),
            Golden("06_card_c09", card),
            Golden("07_card_lockout", companion("05_card_lockout")),
            Golden("08_card_timeout", card.copy(proposal = p.copy(state = ProposalState.NOT_SENT_TIMEOUT, expires_in_ms = 0), voice = Voice(VoiceState.IDLE))),
            Golden("09_card_sent", card.copy(proposal = p.copy(state = ProposalState.SENT), voice = Voice(VoiceState.IDLE))),
            Golden("10_card_no_ack", card.copy(proposal = p.copy(state = ProposalState.NO_ACK), voice = Voice(VoiceState.IDLE))),
            Golden("11_card_acked", card.copy(proposal = p.copy(state = ProposalState.ACKED), voice = Voice(VoiceState.IDLE))),
            Golden("12_card_two_finger_hold", card, Live(holdProgress = 0.6f)),
            Golden("13_stop_all_hold", companion("07_stop_toast_declutter_warn")),
            Golden("14_stop_d2_hold", idle.copy(toast = ToastView("D2 HOLD", Tier.CAUTION, 2500))),
            Golden("15_stop_hold_not_sent", idle.copy(toast = ToastView("D2 HOLD NOT SENT · LINK", Tier.WARNING, 2500))),
            Golden("16_night", idle.copy(mode = Mode.NIGHT), persistent = true),
            Golden("17_night_inset", companion("08_night_inset_request"), inset),
            Golden("18_inset_frozen", caution.copy(inset = caution.inset!!.copy(label = "D1 · FROZEN 3s", frame_age_ms = 3000)), inset),
            Golden("19_companion_lost", idle, Live(connected = false, sinceStateMs = 6000)),
            Golden("20_heading_unc", caution.copy(operator = caution.operator.copy(heading_unc_deg = 18.0), inset = null)),
            Golden("21_dismissed_undo", companion("09_gesture_dismiss_undo")),
            Golden("22_link_lost_data_stale", companion("10_link_lost_stale_clusters"), inset),
            Golden("23_declutter_min", caution.copy(declutter = Declutter.MIN, minimap = caution.minimap.copy(
                entities = caution.minimap.entities.filter { it.kind != EntityKind.POINT && (it.kind != EntityKind.UNKNOWN || it.marked || it.ref == "t-0001") },
                clusters = emptyList())), inset),
            Golden("24_declutter_warn", warning.copy(declutter = Declutter.WARN, inset = null, minimap = warning.minimap.copy(
                entities = warning.minimap.entities.filter { it.kind in setOf(EntityKind.SELF, EntityKind.OWN_DRONE) || it.ref == warning.tape.carets.firstOrNull { c -> c.style == CaretStyle.WARNING }?.ref },
                clusters = emptyList()))),
            Golden("25_quiet_hint", idle.copy(quiet = true, voice = Voice(VoiceState.IDLE)), persistent = true),
            Golden("26_listening_partial", idle.copy(voice = Voice(VoiceState.LISTENING, partial = "drone two watch the vehicle north of the tree line by the road"))),
            Golden("27_fixture_alert_banner", fixture("alert_banner")),
            Golden("28_fixture_confirm_card", fixture("confirm_card")),
            Golden("29_fixture_night_warn_inset", fixture("night_warn_inset"), inset),
            Golden("30_three_drones_chips", idle.copy(assets = idle.assets + idle.assets[0].copy(asset_id = "drone3", chip = "D3")), persistent = true),
            // GLS-1: a toast over a card awaiting confirmation goes to the toast slot (hint row); the card stays.
            Golden("31_card_toast_too_loud", card.copy(toast = ToastView("TOO LOUD · TAP TO CONFIRM", Tier.CAUTION, 2000))),
            // GLS-4: why the companion is lost; a mic that failed to open.
            Golden("32_companion_lost_auth", idle, Live(connected = false, sinceStateMs = 6000, linkNote = "AUTH REFUSED · 4401 bad token")),
            Golden("33_mic_error", idle.copy(voice = Voice(VoiceState.IDLE)), Live(micError = "AudioRecord init failed")),
            // BACKLOG #8: a CAUTION queued while the card is open and no banner is under it: +N on the card.
            Golden("34_card_queue_no_banner", companion("11_card_queue_no_banner")),
            // BACKLOG #9: SENT with the adapter-side ETA (116 s → `SENT · ETA 2 min`).
            Golden("35_card_sent_eta", companion("12_card_sent_eta")),
            // R2-8: a WARNING toast over a card awaiting confirmation takes the banner; the card stays held.
            Golden("36_card_warning_toast", card.copy(toast = ToastView("D2 HOLD FAILED · NO LOITER", Tier.WARNING, 2000))),
        )
    }

    /** The six key states for the team presentation sheet (dist/hud-contact-sheet.png). */
    val KEY = listOf(
        "01_idle" to "Idle", "02_caution_vehicle_inset" to "Alert banner + drone inset", "06_card_c09" to "Read-back card",
        "03_warning_contact_close" to "WARNING + drone inset", "17_night_inset" to "Night mode", "13_stop_all_hold" to "Safety stop toast",
    )
}
