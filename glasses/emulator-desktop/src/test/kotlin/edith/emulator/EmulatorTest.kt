package edith.emulator

import edith.hud.HudJson
import edith.hud.HudState
import edith.hud.toJsonElement
import io.ktor.server.application.install
import io.ktor.server.cio.CIO
import io.ktor.server.engine.embeddedServer
import io.ktor.server.routing.routing
import io.ktor.server.websocket.WebSockets
import io.ktor.server.websocket.webSocket
import io.ktor.websocket.Frame
import io.ktor.websocket.readText
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.io.File
import java.net.ServerSocket
import java.util.Collections
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

class EmulatorTest {
    private val root = File(System.getProperty("edith.repoRoot") ?: "../..")
    private val goldens = File(root, "companion/tests/hud/golden").listFiles()!!.filter { it.extension == "json" }.sorted()

    @Test fun replayRendersGoldenSequenceHeadless() {
        val tmp = createTempDir()
        val jsonl = File(tmp, "seq.jsonl")
        jsonl.writeText(goldens.joinToString("\n") { HudState.parse(it.readText()).toJsonElement().toString() } + "\n")
        val out = File(tmp, "out")
        assertEquals(goldens.size, replay(jsonl, out))
        val pngs = out.listFiles()!!.filter { it.name.endsWith(".png") }
        assertEquals(goldens.size * 2, pngs.size)
        assertTrue(pngs.all { it.length() > 2000 && it.readBytes().take(4) == listOf(0x89.toByte(), 'P'.code.toByte(), 'N'.code.toByte(), 'G'.code.toByte()) })
        tmp.deleteRecursively()
    }

    /**
     * Fake companion on /v1/ws: the emulator (the APK's HudSession + CompanionLink + InputFsm, S1)
     * connects as `emulator` for 10 s and renders ≥15 snapshots; card_shown arrives only after the
     * card is in a drawn frame; keys go through InputFsm (H = two pointers held → two_finger_hold
     * with the drawn card's ctx; Space hold → ptt_down + voice session); `sys.ping` is answered.
     */
    @Test fun connectsToCompanionAndEmitsCardShownFromDrawPass() {
        val port = ServerSocket(0).use { it.localPort }
        val received = Collections.synchronizedList(mutableListOf<Pair<String, String>>())
        val bodies = Collections.synchronizedList(mutableListOf<Pair<String, kotlinx.serialization.json.JsonObject>>())
        val states = goldens.map { HudState.parse(it.readText()) }
        val card = states.first { it.proposal != null && it.toast == null }
        val server = embeddedServer(CIO, port = port, host = "127.0.0.1") {
            install(WebSockets)
            routing {
                webSocket("/v1/ws") {
                    launch {
                        var seq = 0L; var k = 0
                        while (true) {
                            val st = if (k++ < 40) states[0] else card // idle for ~4 s, then the card
                            send(Frame.Text(envelope("hud.state", seq++, st.toJsonElement().toString())))
                            if (k == 20) send(Frame.Text(envelope("sys.ping", seq++, """{"t0_ms":42}""")))
                            delay(100)
                        }
                    }
                    for (f in incoming) if (f is Frame.Text) {
                        val o = HudJson.parseToJsonElement(f.readText()).jsonObject
                        val type = o["type"]!!.jsonPrimitive.content
                        val body = o["body"]!!.jsonObject
                        bodies += type to body
                        (body["kind"] ?: body["role"])?.let { received += type to it.jsonPrimitive.content }
                    }
                }
            }
        }.start(wait = false)
        try {
            val n = headlessConnect("ws://127.0.0.1:$port/v1/ws", "test-token", 10.0, null) { emu, t ->
                when {
                    t in 6000..6100 -> emu.key(EmuKey.H, true)          // card on screen by now
                    t in 7300..7400 -> emu.key(EmuKey.H, false)
                    t in 8000..8100 -> emu.key(EmuKey.SPACE, true)
                    t in 8600..8700 -> emu.key(EmuKey.SPACE, false)
                }
            }
            assertTrue(n >= 15, "rendered $n snapshots")
        } finally { server.stop(100, 500) }
        val got = received.toList()
        assertEquals("sys.hello" to "emulator", got.first())
        assertEquals(1, got.count { it == ("hud.event" to "card_shown") }, got.toString())
        val inputs = bodies.filter { it.first == "input.event" }.map { it.second }
        val two = inputs.single { it["kind"]!!.jsonPrimitive.content == "two_finger_hold" }
        assertTrue(two["duration_ms"]!!.jsonPrimitive.content.toLong() >= 1000, two.toString())
        assertEquals(card.proposal!!.proposal_id, two["ctx"]!!.jsonObject["proposal_id"]!!.jsonPrimitive.content)
        assertEquals(listOf("two_finger_hold", "ptt_down", "ptt_up"), inputs.map { it["kind"]!!.jsonPrimitive.content })
        val types = bodies.map { it.first }
        assertTrue(types.indexOf("voice.session.start") in 0 until types.indexOf("voice.session.stop"), types.toString())
        assertEquals("42", bodies.first { it.first == "sys.pong" }.second["t0_ms"]!!.jsonPrimitive.content)
        assertTrue(types.contains("head.pose"))
    }

    private fun envelope(type: String, seq: Long, body: String) =
        """{"v":1,"type":"$type","id":"x-$seq","ts_ms":${1795000000000 + seq},"src":"companion-01","seq":$seq,"body":$body}"""
}
