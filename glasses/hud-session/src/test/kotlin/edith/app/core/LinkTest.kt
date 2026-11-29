package edith.app.core

import edith.hud.FrameContent
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.OkHttpClient
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

/**
 * The companion link against a local WebSocket peer (MockWebServer): `sys.hello` with the
 * provisioned token is the first frame of every connection; after the peer drops us the link
 * reconnects, says hello again, and the draw pass re-emits `card_shown` for the card still on
 * screen (C105). `hud.state` is parsed and `sys.ping` answered.
 */
class LinkTest {
    private val server = MockWebServer()
    private val http = OkHttpClient()

    /** One server-side connection: every text frame it received, and the socket to talk back. */
    private class Peer : WebSocketListener() {
        val rx = LinkedBlockingQueue<JsonObject>()
        @Volatile var ws: WebSocket? = null
        override fun onOpen(webSocket: WebSocket, response: Response) { ws = webSocket }
        override fun onMessage(webSocket: WebSocket, text: String) { rx += Json.parseToJsonElement(text).jsonObject }
        fun next(): JsonObject = rx.poll(5, TimeUnit.SECONDS) ?: error("no message from the glasses")
        fun nextOf(type: String): JsonObject { while (true) { val m = next(); if (m["type"]!!.jsonPrimitive.content == type) return m } }
    }

    private val peers = listOf(Peer(), Peer())

    @After fun tearDown() {
        peers.forEach { p -> runCatching { p.ws?.close(1000, null) } }
        http.dispatcher.cancelAll()
        runCatching { server.shutdown() }   // open upgraded sockets can outlive the test briefly
    }

    private val state = HudStateFixture.withCard

    @Test fun helloTokenFirstThenReconnectReEmitsCardShown() {
        peers.forEach { server.enqueue(MockResponse().withWebSocketUpgrade(it)) }
        server.start()
        val url = "ws://127.0.0.1:${server.port}/v1/ws"
        val s = session(AppConfig(ws = url, token = "tok-42", src = "glasses-07"), Clock(), FakeMic(), FakeTransport())
        val link = CompanionLink(http, { s.cfg.ws }, { s.helloEnvelope() }, s, backoffMs = listOf(100))
        s.transport = link
        link.start()
        try {
            val p1 = peers[0]
            val hello = p1.next()                                         // the very first frame
            assertEquals("sys.hello", hello["type"]!!.jsonPrimitive.content)
            val body = hello["body"]!!.jsonObject
            assertEquals("tok-42", body["token"]!!.jsonPrimitive.content)
            assertEquals("glasses", body["role"]!!.jsonPrimitive.content)
            assertEquals("glasses-07", hello["src"]!!.jsonPrimitive.content)
            waitFor { link.connected }
            p1.ws!!.send(envelope("hud.state", state))
            p1.ws!!.send(envelope("sys.ping", """{"t0_ms":123}"""))
            waitFor { s.state != null }
            assertEquals("p-0001", s.state!!.proposal!!.proposal_id)
            assertEquals("123", p1.nextOf("sys.pong")["body"]!!.jsonObject["t0_ms"]!!.jsonPrimitive.content)

            val drawn = FrameContent().apply { cardRef = "p-0001" }
            s.onFrameDrawn(drawn)                                         // the draw pass, not receipt
            val shown = p1.nextOf("hud.event")["body"]!!.jsonObject
            assertEquals("card_shown", shown["kind"]!!.jsonPrimitive.content)
            assertEquals("p-0001", shown["ref"]!!.jsonPrimitive.content)
            s.onFrameDrawn(drawn); s.onFrameDrawn(drawn)                  // once per proposal
            s.sendPing()
            assertEquals("sys.ping", p1.next()["type"]!!.jsonPrimitive.content)   // nothing else in between

            p1.ws!!.close(1001, "companion restart")                     // drop the glasses
            val p2 = peers[1]
            val hello2 = p2.next()
            assertEquals("sys.hello", hello2["type"]!!.jsonPrimitive.content)
            assertEquals("tok-42", hello2["body"]!!.jsonObject["token"]!!.jsonPrimitive.content)
            waitFor { link.connected }
            s.onFrameDrawn(drawn)                                         // card still visible after reconnect
            val again = p2.nextOf("hud.event")["body"]!!.jsonObject
            assertEquals("card_shown", again["kind"]!!.jsonPrimitive.content)
            assertEquals("p-0001", again["ref"]!!.jsonPrimitive.content)
            assertEquals(2, link.connects)
            s.onFrameDrawn(FrameContent())                                // card removed
            assertEquals("card_cleared", p2.nextOf("hud.event")["body"]!!.jsonObject["kind"]!!.jsonPrimitive.content)
        } finally { link.shutdown() }
    }

    /** GLS-7: a refused hello (4401/4403) stops the reconnect loop and the reason is kept for the HUD. */
    @Test fun authRefusalStopsReconnectingAndSaysWhy() {
        class Refuser : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) { webSocket.close(4401, "bad token") }
        }
        repeat(5) { server.enqueue(MockResponse().withWebSocketUpgrade(Refuser())) }
        server.start()
        val s = session(AppConfig(ws = "ws://127.0.0.1:${server.port}/v1/ws", token = "wrong"), Clock(), FakeMic(), FakeTransport())
        val link = CompanionLink(http, { s.cfg.ws }, { s.helloEnvelope() }, s, backoffMs = listOf(50))
        s.transport = link
        link.start()
        try {
            waitFor { link.refused != null }
            Thread.sleep(600)                                          // many backoff periods
            assertEquals(1, server.requestCount)
            assertTrue(link.refused!!, link.refused!!.startsWith("4401"))
            assertEquals("AUTH REFUSED · 4401 bad token", s.live(0, null, null).linkNote)
            link.restart()                                             // re-provisioning tries again
            waitFor { server.requestCount == 2 }
        } finally { link.shutdown() }
    }

    /** R2-7: re-provisioning after a refusal reconnects even when nothing changed (the companion restarted with that token). */
    @Test fun reprovisioningAfterARefusalReconnectsWithTheSameToken() {
        class Refuser : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) { webSocket.close(4401, "bad token") }
        }
        server.enqueue(MockResponse().withWebSocketUpgrade(Refuser()))
        server.enqueue(MockResponse().withWebSocketUpgrade(peers[0]))
        server.start()
        val s = session(AppConfig(ws = "ws://127.0.0.1:${server.port}/v1/ws", token = "T"), Clock(), FakeMic(), FakeTransport())
        val link = CompanionLink(http, { s.cfg.ws }, { s.helloEnvelope() }, s, backoffMs = listOf(50))
        s.transport = link
        link.start()
        try {
            waitFor { link.refused != null }
            link.reprovision(changed = false)                          // same ws, token and src
            assertEquals("sys.hello", peers[0].next()["type"]!!.jsonPrimitive.content)
            waitFor { link.connected }
            assertEquals(null, link.refused)
            assertEquals(2, link.connects)                             // the refused one, then this one
            link.reprovision(changed = false)                          // connected and not refused: left alone
            Thread.sleep(200)
            assertEquals(2, link.connects)
        } finally { link.shutdown() }
    }

    /** R2-4: shutdown (HudActivity.onDestroy) during a connect to a hung companion never throws on OkHttp's thread. */
    @Test fun shutdownDuringAnInFlightConnectNeverThrowsOnOkHttpsThread() {
        val uncaught = java.util.Collections.synchronizedList(mutableListOf<Throwable>())
        val old = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { _, e -> uncaught += e }
        val hung = java.net.ServerSocket(0)
        val acceptor = Thread {                                          // accepts, says nothing, closes after 600 ms
            runCatching { while (true) { val c = hung.accept(); Thread { Thread.sleep(600); c.close() }.start() } }
        }.apply { isDaemon = true; start() }
        try {
            val s = session(AppConfig(ws = "ws://127.0.0.1:${hung.localPort}/v1/ws"), Clock(), FakeMic(), FakeTransport())
            val link = CompanionLink(http, { s.cfg.ws }, { s.helloEnvelope() }, s)
            link.start()
            Thread.sleep(150)
            link.stop(); link.shutdown()                                // onStop, onDestroy
            Thread.sleep(1200)
            assertEquals(emptyList<Throwable>(), uncaught.toList())
        } finally {
            Thread.setDefaultUncaughtExceptionHandler(old)
            hung.close(); acceptor.interrupt()
        }
    }

    /** GLS-7: backoff 250, 500, 1000, 2000 ms with ±25% jitter, never above 2 s; reset only by the companion's first frame. */
    @Test fun backoffIsCappedAt2sWithJitter() {
        val d = (0..6).map { CompanionLink.delayMs(listOf(250, 500, 1000, 2000), it, 0.5) }
        assertEquals(listOf(250L, 500L, 1000L, 2000L, 2000L, 2000L, 2000L), d)
        assertEquals(1500L, CompanionLink.delayMs(listOf(250, 500, 1000, 2000), 9, 0.0))
        assertEquals(2000L, CompanionLink.delayMs(listOf(250, 500, 1000, 2000), 9, 1.0))
        assertEquals(1250L, CompanionLink.delayMs(listOf(250, 500, 1000, 2000), 2, 1.0))
    }

    @Test fun unprovisionedLinkNeverConnects() {
        val s = session(AppConfig(), Clock(), FakeMic(), FakeTransport())
        val link = CompanionLink(http, { s.cfg.ws }, { s.helloEnvelope() }, s, backoffMs = listOf(50))
        link.start(); Thread.sleep(200)
        assertTrue(!link.connected && link.lastClose == "not provisioned")
        link.shutdown()
    }

    private fun envelope(type: String, body: String) =
        """{"v":1,"type":"$type","id":"00000000-0000-4000-8000-000000000000","ts_ms":1795000000000,"src":"companion-01","seq":1,"body":$body}"""

    private fun waitFor(cond: () -> Boolean) {
        val end = System.currentTimeMillis() + 5000
        while (!cond()) { if (System.currentTimeMillis() > end) error("timeout"); Thread.sleep(10) }
    }
}

/** A minimal valid HudState with an open confirm card (schemas/v1/HudState). */
object HudStateFixture {
    val withCard = """
    {"seq":1,"ts_ms":1795000000000,"mode":"day","declutter":"full","quiet":false,
     "operator":{"lat":40.07,"lon":-88.63,"heading_deg":10.0,"heading_unc_deg":3.0},
     "status":{"tak":"ok","gps":"sim","companion_battery_pct":null,"data_age_ms":0,"rec":false},
     "assets":[],"minimap":{"range_m":500.0,"entities":[],"clusters":[]},"tape":{"carets":[]},
     "voice":{"state":"await_confirm"},
     "proposal":{"proposal_id":"p-0001","rows":["DRONE 1 → ORBIT","contact 3 · r 150 m"],"expires_in_ms":10000,
                 "lockout_in_ms":0,"confirm_with":["voice","touch_temple"],"state":"await_confirm"}}
    """.trimIndent()
}
