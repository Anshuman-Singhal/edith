package edith.hud

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.graphics.asComposeImageBitmap
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.unit.Density
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/** hud.event from the draw pass (C48, C105, C101). */
class HudEventTest {
    private val events = mutableListOf<HudEvent>()
    private var now = 1_000L
    private val emitter = HudEventEmitter({ now }) { events += it }
    private fun frame(st: HudState?, live: Live = Live()) { now += 33; HudJvm.renderEye(st, live, emitter) }
    private fun kinds() = events.map { "${it.kind.name.lowercase()}:${it.ref}" }

    private val card = GoldenStates.companion("06_card_open_caution_queued")
    private val alertOnly = card.copy(proposal = null, voice = Voice(VoiceState.IDLE))

    @Test fun cardShownOnceFromFirstFrameThenReconnectAndClear() {
        frame(alertOnly); frame(alertOnly)
        assertEquals(listOf("alert_shown:al-0001"), kinds())
        // Receipt alone emits nothing: only a drawn frame does.
        events.clear()
        frame(card); frame(card); frame(card)
        assertEquals(listOf("alert_cleared:al-0001", "card_shown:p-0001"), kinds(), "card covers the banner (C101)")
        assertEquals(1, events.count { it.kind == HudEventKind.CARD_SHOWN })
        events.clear()
        emitter.onReconnect()
        frame(card); frame(card)
        assertEquals(listOf("card_shown:p-0001"), kinds(), "re-emitted after reconnect while visible")
        events.clear()
        frame(alertOnly)
        assertEquals(listOf("card_cleared:p-0001", "alert_shown:al-0001"), kinds())
        assertTrue(events.all { it.ts_ms > 1_000L })
    }

    /** GLS-1: a toast never displaces a card awaiting confirmation; it goes to the toast slot, and no card_cleared is sent. */
    @Test fun toastOverAVisibleCardKeepsTheCardAndEmitsNoCardCleared() {
        frame(card)
        events.clear()
        val loud = card.copy(toast = ToastView("TOO LOUD · TAP TO CONFIRM", Tier.CAUTION, 2000))
        val (_, fc) = HudJvm.renderEye(loud, Live(), emitter)
        assertEquals("p-0001", fc.cardRef, "the card is still drawn")
        assertTrue(fc.runs.any { it.region == Region.HINT && it.text == "TOO LOUD · TAP TO CONFIRM" }, fc.runs.map { it.text }.toString())
        assertTrue(fc.runs.none { it.region == Region.BANNER && it.text.startsWith("TOO LOUD") })
        assertTrue(events.isEmpty(), kinds().toString())
        // NO ALERT (card open), REJECTED …: same rule, also when voice is not awaiting (transcript slot)
        val (_, fc2) = HudJvm.renderEye(card.copy(voice = Voice(VoiceState.PROCESSING), toast = ToastView("NO ALERT (card open)", Tier.ADVISORY, 2000)), Live(), emitter)
        assertEquals("p-0001", fc2.cardRef)
        assertTrue(fc2.runs.any { it.region == Region.TRANSCRIPT && it.text == "NO ALERT (card open)" })
        assertTrue(events.isEmpty(), kinds().toString())
    }

    /**
     * R2-8: a WARNING toast (`D2 HOLD FAILED · …`) raised while a card awaits confirmation is never
     * shrunk into the toast slot: it takes the banner like any toast (tier glyph, 28 px), the card
     * stays held (no card_cleared) without its confirm hint, and is drawn again, unannounced, when
     * the toast ends.
     */
    @Test fun warningToastOverAnOpenCardTakesTheBannerAndTheCardStays() {
        frame(card)
        events.clear()
        val failed = card.copy(toast = ToastView("D2 HOLD FAILED · NO LOITER", Tier.WARNING, 2000))
        val (_, fc) = HudJvm.renderEye(failed, Live(), emitter)
        assertTrue(fc.runs.any { it.region == Region.BANNER && it.text == "D2 HOLD FAILED · NO LOITER" && it.px == 28f }, fc.runs.toString())
        assertTrue(fc.runs.none { it.region == Region.HINT }, "no confirm hint for a card that is not drawn: ${fc.runs}")
        assertEquals(null, fc.cardRef)
        assertEquals("p-0001", fc.cardHeld)
        assertTrue(events.isEmpty(), kinds().toString())
        val (_, fc2) = HudJvm.renderEye(failed, Live(sinceStateMs = 2500), emitter)   // the toast expired locally
        assertEquals("p-0001", fc2.cardRef)
        assertTrue(events.isEmpty(), "covered and drawn again: not re-announced: ${kinds()}")
    }

    /** GLS-1: card_cleared means the companion removed the card from HudState, never local occlusion. */
    @Test fun cardClearedOnlyWhenTheProposalLeavesTheState() {
        frame(card)
        events.clear()
        frame(card, Live(connected = false, sinceStateMs = 4000))               // COMPANION LOST covers it
        assertTrue(events.none { it.kind == HudEventKind.CARD_CLEARED }, kinds().toString())
        frame(card)
        assertTrue(events.none { it.kind == HudEventKind.CARD_SHOWN }, "still announced: ${kinds()}")
        frame(alertOnly)
        assertEquals(1, events.count { it.kind == HudEventKind.CARD_CLEARED })
    }

    /** A card that is no longer awaiting (sent/acked) may sit under a stop toast; it is announced when it is drawn. */
    @Test fun settledCardHiddenByToastIsNotShownUntilDrawn() {
        val covered = card.copy(proposal = card.proposal!!.copy(state = ProposalState.ACKED), toast = ToastView("ALL HOLD", Tier.CAUTION, 2000))
        frame(covered)
        assertTrue(events.none { it.kind == HudEventKind.CARD_SHOWN })
        frame(covered, Live(sinceStateMs = 2500)) // toast expired locally → card drawn now
        assertEquals(1, events.count { it.kind == HudEventKind.CARD_SHOWN })
    }

    /** GLS-4: the COMPANION LOST line says why, a mic failure shows MIC ERR, and the debug overlay draws its lines. */
    @Test fun diagnosticsAreDrawn() {
        val idle = GoldenStates.companion("01_idle_landed")
        val (_, lost) = HudJvm.renderEye(idle, Live(connected = false, sinceStateMs = 6000, linkNote = "AUTH REFUSED · 4401 bad token"))
        assertTrue(lost.runs.any { it.region == Region.BANNER && it.text.startsWith("AUTH REFUSED · 4401") }, lost.runs.map { it.text }.toString())
        val (_, never) = HudJvm.renderEye(null, Live(connected = false, linkNote = "NOT PROVISIONED"))
        assertTrue(never.runs.any { it.text == "NOT PROVISIONED" })
        val (_, mic) = HudJvm.renderEye(idle, Live(micError = "AudioRecord init failed"))
        assertTrue(mic.runs.any { it.region == Region.VOICE && it.text == "MIC ERR" })
        val (_, dbg) = HudJvm.renderEye(idle, Live(debug = listOf("input raw slop 15 hold 300", "fsm tap ptt_down ptt_up")))
        assertEquals(listOf("input raw slop 15 hold 300", "fsm tap ptt_down ptt_up"), dbg.runs.filter { it.region == Region.DEBUG }.map { it.text })
    }

    @Test fun insetOpenClose() {
        val c = GoldenStates.companion("02_caution_vehicle_inset")
        frame(c); frame(c.copy(inset = null))
        assertEquals(listOf("alert_shown:al-0001", "inset_open:${c.inset!!.stream}", "inset_close:${c.inset.stream}"), kinds())
    }

    /** What StereoCompositor gives for a 2:1+ window (CompositorTest in :hud-session checks it for 1280×480). */
    private fun sbsSlots(sz: androidx.compose.ui.geometry.Size) =
        listOf(Slot(0f, 0f, 1f, 640, 480), Slot(sz.width / 2, 0f, 1f, 640, 480))

    /** The GraphicsLayer stereo path (emulator / app) draws the same pixels as the headless SBS and emits from its draw pass. */
    @Test fun stereoViewViaGraphicsLayer() {
        val st = mutableStateOf<HudState?>(card)
        val scene = ImageComposeScene(1280, 480, Density(1f)) {
            HudStereoView(HudJvm.renderer, { sz -> StereoFrame(st.value, Live(), sbsSlots(sz)) }, emitter::onFrameDrawn)
        }
        val img = scene.render().let { org.jetbrains.skia.Bitmap.makeFromImage(it) }
        scene.close()
        val composeImg = img.asComposeImageBitmap()
        val ref = HudJvm.renderSbs(HudJvm.renderEye(card).first)
        val d = GoldenTest.diffFraction(composeImg, ref)
        assertTrue(d < 0.005, "GraphicsLayer SBS differs from headless SBS by ${d * 100}%")
        assertEquals(1, events.count { it.kind == HudEventKind.CARD_SHOWN })
    }

    /** BACKLOG #9: SENT shows the ETA, counted down from receipt; without one, the callsign. */
    @Test fun sentCardShowsEtaCountedDownFromReceipt() {
        val sent = GoldenStates.companion("12_card_sent_eta")
        fun header(st: HudState, since: Long) =
            HudJvm.renderEye(st, Live(sinceStateMs = since)).second.runs.first { it.text.startsWith("SENT") }.text
        assertEquals("SENT · ETA 2 min", header(sent, 0))
        assertEquals("SENT · ETA 56 s", header(sent, 60_000))
        assertEquals("SENT · ETA 0 s", header(sent, 600_000))
        assertEquals("SENT · DRONE 1", header(sent.copy(proposal = sent.proposal!!.copy(eta_s = null)), 0))
    }
}
