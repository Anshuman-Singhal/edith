package edith.app.core

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.nio.ByteBuffer

/** Test doubles: a recording transport, a fake mic and a session wired to manual clocks. */
class FakeTransport(override var connected: Boolean = true) : Transport {
    sealed interface Msg
    data class Text(val type: String, val body: JsonObject) : Msg
    data class Bin(val header: JsonObject, val payload: ByteArray) : Msg

    val msgs = mutableListOf<Msg>()
    override fun sendText(s: String): Boolean {
        val o = Json.parseToJsonElement(s).jsonObject
        msgs += Text(o["type"]!!.jsonPrimitive.content, o["body"]!!.jsonObject); return true
    }
    override fun sendBinary(b: ByteArray): Boolean { val (h, p) = BinFrame.unpack(b); msgs += Bin(h, p); return true }

    fun texts(type: String? = null) = msgs.filterIsInstance<Text>().filter { type == null || it.type == type }
    fun inputs() = texts("input.event").map { it.body }
    fun kinds() = inputs().map { it["kind"]!!.jsonPrimitive.content }
    fun audio() = msgs.filterIsInstance<Bin>().filter { it.header["stream"]!!.jsonPrimitive.content == "audio.up" }
}

class FakeMic : MicControl {
    override var isOpen = false
    override var error: String? = null
    var failOpen: String? = null
    var opens = 0
    var closes = 0
    override fun open() { isOpen = true; opens++; error = failOpen }
    override fun close() { isOpen = false; closes++ }
}

class Clock(var t: Long = 10_000)

fun frameAt(tStart: Long): PcmFrame = PcmFrame(ByteBuffer.allocate(640).putLong(tStart).array(), tStart)
fun frameT(payload: ByteArray): Long = ByteBuffer.wrap(payload).long

fun session(cfg: AppConfig = AppConfig(ws = "ws://x", token = "t"), clock: Clock = Clock(), mic: FakeMic = FakeMic(),
            tr: FakeTransport = FakeTransport()): HudSession =
    HudSession(cfg, { clock.t }, { 1_795_000_000_000 + clock.t }, mic, Wire.Device("test", "fp", 31)).also { it.transport = tr }
