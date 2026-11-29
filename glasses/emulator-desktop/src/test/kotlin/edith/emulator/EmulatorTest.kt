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
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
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

    /** Fake companion on /v1/ws: the emulator connects as `emulator` for 10 s, renders ≥15 snapshots, and card_shown arrives only after the card is in a drawn frame. */
    @Test fun connectsToCompanionAndEmitsCardShownFromDrawPass() {
        val port = ServerSocket(0).use { it.localPort }
        val received = Collections.synchronizedList(mutableListOf<Pair<String, String>>())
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
                            send(Frame.Text(buildJsonObject {
                                put("v", 1); put("type", "hud.state"); put("id", "x-$seq"); put("ts_ms", 1795000000000 + seq)
                                put("src", "companion-01"); put("seq", seq++); put("body", st.toJsonElement())
                            }.toString()))
                            delay(100)
                        }
                    }
                    for (f in incoming) if (f is Frame.Text) {
                        val o = HudJson.parseToJsonElement(f.readText()).jsonObject
                        val type = o["type"]!!.jsonPrimitive.content
                        val body = o["body"]!!.jsonObject
                        received += type to (body["kind"] ?: body["role"])!!.jsonPrimitive.content
                    }
                }
            }
        }.start(wait = false)
        try {
            val n = headlessConnect("ws://127.0.0.1:$port/v1/ws", "test-token", 10.0, null)
            assertTrue(n >= 15, "rendered $n snapshots")
        } finally { server.stop(100, 500) }
        val got = received.toList()
        assertEquals("sys.hello" to "emulator", got.first())
        assertEquals(1, got.count { it == ("hud.event" to "card_shown") }, got.toString())
    }
}
