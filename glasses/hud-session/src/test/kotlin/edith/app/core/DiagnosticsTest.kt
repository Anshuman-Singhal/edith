package edith.app.core

import edith.hud.FrameContent
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** GLS-4: day-one failures are visible on the HUD (Live) and in logcat (the session's log hook). */
class DiagnosticsTest {
    private val clock = Clock(10_000)
    private val tr = FakeTransport()
    private val logs = mutableListOf<String>()
    private fun s(cfg: AppConfig = AppConfig(ws = "ws://x", token = "t")) =
        session(cfg, clock, FakeMic(), tr).also { it.log = { lvl, tag, msg -> logs += "$lvl/$tag: $msg" } }

    private fun envelope(type: String, body: String) =
        """{"v":1,"type":"$type","id":"00000000-0000-4000-8000-000000000000","ts_ms":1795000000000,"src":"companion-01","seq":1,"body":$body}"""

    @Test fun linkNoteSaysWhyTheCompanionIsLost() {
        assertEquals("NOT PROVISIONED", s(AppConfig()).live(clock.t, null, null).linkNote)
        val a = s()
        tr.connected = false
        a.onClosed(4401, "bad token")
        val l = a.live(clock.t, null, null)
        assertFalse(l.connected)
        assertEquals("AUTH REFUSED · 4401 bad token", l.linkNote)
        a.onClosed(4403, "role glasses refused: text injection is enabled (C87)")
        assertTrue(a.live(clock.t, null, null).linkNote!!.startsWith("AUTH REFUSED · 4403 role glasses refused"))
        a.onClosed(-1, "ConnectException: Failed to connect")
        assertEquals("LINK -1 ConnectException: Failed to connect", a.live(clock.t, null, null).linkNote)
        assertTrue(logs.any { it.startsWith("W/edith.link: closed 4401 bad token") })
    }

    @Test fun connectedWithoutAValidStateFor3sIsLostAndTheParseErrorIsCountedAndLogged() {
        val a = s()
        a.onOpen()
        a.onText(envelope("hud.state", HudStateFixture.withCard))
        assertTrue(a.live(clock.t, null, null).connected)
        clock.t += 1000
        val drifted = HudStateFixture.withCard.replace("\"mode\":\"day\"", "\"mode\":\"dusk\"")   // a new enum value
        repeat(3) { a.onText(envelope("hud.state", drifted)); a.onText(envelope("sys.pong", """{"t0_ms":1}""")) }
        assertEquals(3, a.stateErrors)
        assertEquals(1, logs.count { it.startsWith("W/edith.link: hud.state rejected") })   // logged once, counted always
        assertTrue(a.live(clock.t, null, null).connected)                                  // 1 s: still fine
        clock.t += 2500
        val l = a.live(clock.t, null, null)
        assertFalse("pongs keep the socket fresh, but no valid state for 3.5 s", l.connected)
        assertTrue(l.linkNote!!, l.linkNote!!.startsWith("BAD HUD.STATE"))
    }

    @Test fun fsmOutputsAreLoggedAndShownInTheDebugOverlay() {
        val a = s(AppConfig(ws = "ws://x", token = "t", debug = true))
        a.touch(Touch(TouchAction.DOWN, 10_000, 1)); clock.t = 10_100
        a.touch(Touch(TouchAction.UP, 10_100, 1))
        assertTrue(logs.toString(), logs.any { it.startsWith("I/edith.input: tap seq=") })
        val dbg = a.live(clock.t, null, null).debug
        assertTrue(dbg.toString(), dbg.any { it.contains("input auto") && it.contains("slop 8") })
        assertTrue(dbg.toString(), dbg.any { it.contains("tap") })
        assertTrue(s().live(clock.t, null, null).debug.isEmpty())                            // off by default
    }

    @Test fun cardStaysAnnouncedWhileOnlyLocallyHidden() {
        val a = s()
        a.onOpen()
        a.onText(envelope("hud.state", HudStateFixture.withCard))
        a.onFrameDrawn(FrameContent().apply { cardRef = "p-0001"; cardHeld = "p-0001" })
        a.onFrameDrawn(FrameContent().apply { cardHeld = "p-0001" })                          // COMPANION LOST covers it
        assertEquals(listOf("card_shown"), tr.texts("hud.event").map { it.body["kind"].toString().trim('"') })
        assertNull(a.voiceSessionId)
    }
}
