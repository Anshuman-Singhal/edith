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

    @Test fun cardHiddenByToastIsNeverShown() {
        val covered = card.copy(toast = ToastView("ALL HOLD", Tier.CAUTION, 2000))
        frame(covered)
        assertTrue(events.none { it.kind == HudEventKind.CARD_SHOWN })
        frame(covered, Live(sinceStateMs = 2500)) // toast expired locally → card drawn now
        assertEquals(1, events.count { it.kind == HudEventKind.CARD_SHOWN })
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
}
