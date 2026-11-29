package edith.hud

import io.ktor.client.HttpClient
import io.ktor.client.plugins.websocket.webSocket
import io.ktor.websocket.Frame
import io.ktor.websocket.readText
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import kotlinx.serialization.json.putJsonObject
import kotlin.random.Random

@Serializable enum class InputKind {
    tap, double_tap, triple_tap, slide_fwd, slide_back, slide_up, slide_down, ptt_down, ptt_up,
    two_finger_hold, back, bt_ptt_down, bt_ptt_up,
}

@Serializable data class InputCtx(val proposal_id: String? = null, val alert_id: String? = null)

@Serializable data class InputEvent(
    val kind: InputKind, val gesture_seq: Long, val pointer_count: Int,
    val held_ms: Long? = null, val duration_ms: Long? = null, val ctx: InputCtx? = null,
)

@Serializable data class HeadPose(
    val yaw_deg: Double, val pitch_deg: Double, val roll_deg: Double, val heading_deg: Double,
    val heading_unc_deg: Double, val source: String,
)

/** `sys.hello` for a client role (glasses|emulator|fake): token/device/display/input/caps (interfaces §3). */
fun clientHello(role: String, token: String, model: String, eyeW: Int = 640, eyeH: Int = 480, sbs: Boolean = true): JsonObject =
    buildJsonObject {
        put("role", role)
        putJsonArray("proto") { add(kotlinx.serialization.json.JsonPrimitive(1)) }
        put("token", token)
        putJsonObject("device") { put("model", model); put("fingerprint", "edith/$role"); put("sdk_int", 0) }
        putJsonObject("display") {
            put("win_w", if (sbs) eyeW * 2 else eyeW); put("win_h", eyeH); put("eye_w", eyeW); put("eye_h", eyeH)
            put("eyes", if (sbs) "sbs" else "mono")
        }
        putJsonObject("input") { put("ptt", "hold"); put("temple_confirm", true) }
        putJsonObject("caps") { putJsonArray("inference") {}; put("camera", false); put("tts", false) }
    }

/**
 * Ktor WS client for the companion `/v1/ws` (:7400). Sends `sys.hello`, exposes the latest
 * [HudState], and sends `hud.event` / `input.event` / `head.pose`. Reconnects every second;
 * [onConnected] fires on each (re)connect so the caller can [HudEventEmitter.onReconnect].
 */
class HudClient(
    private val http: HttpClient,
    private val url: String,
    private val hello: JsonObject,
    private val nowMs: () -> Long,
    private val src: String = "emulator-01",
    private val onConnected: () -> Unit = {},
) {
    private val _state = MutableStateFlow<HudState?>(null)
    val state: StateFlow<HudState?> = _state
    private val _connected = MutableStateFlow(false)
    val connected: StateFlow<Boolean> = _connected
    /** Glasses-monotonic receipt time of the latest state (for countdowns; clocks are never compared). */
    var stateReceivedAtMs: Long = 0; private set
    var statesReceived: Int = 0; private set
    private var seq = 0L
    private val outbox = Channel<String>(Channel.BUFFERED)

    fun start(scope: CoroutineScope): Job = scope.launch {
        while (isActive) {
            try {
                http.webSocket(url) {
                    send(Frame.Text(envelope("sys.hello", hello)))
                    _connected.value = true
                    onConnected()
                    val pump = launch { for (m in outbox) send(Frame.Text(m)) }
                    try {
                        for (f in incoming) if (f is Frame.Text) handle(f.readText())
                    } finally { pump.cancel() }
                }
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
            }
            _connected.value = false
            delay(1000)
        }
    }

    private fun handle(raw: String) {
        val env = runCatching { HudJson.decodeFromString(Envelope.serializer(), raw) }.getOrNull() ?: return
        if (env.type == "hud.state") {
            runCatching { HudState.parse(env.body) }.getOrNull()?.let {
                _state.value = it; stateReceivedAtMs = nowMs(); statesReceived++
            }
        }
    }

    fun envelope(type: String, body: JsonObject): String = buildJsonObject {
        put("v", 1); put("type", type); put("id", uuid4()); put("ts_ms", nowMs()); put("src", src); put("seq", seq++)
        put("body", body)
    }.toString()

    fun send(type: String, body: JsonObject) { outbox.trySend(envelope(type, body)) }
    fun sendHudEvent(e: HudEvent) = send("hud.event", HudJson.encodeToJsonElement(HudEvent.serializer(), e).jsonObject)
    fun sendInput(e: InputEvent) = send("input.event", HudJson.encodeToJsonElement(InputEvent.serializer(), e).jsonObject)
    fun sendPose(p: HeadPose) = send("head.pose", HudJson.encodeToJsonElement(HeadPose.serializer(), p).jsonObject)

    companion object {
        fun uuid4(): String {
            val b = Random.nextBytes(16)
            b[6] = ((b[6].toInt() and 0x0f) or 0x40).toByte()
            b[8] = ((b[8].toInt() and 0x3f) or 0x80).toByte()
            val h = b.joinToString("") { ((it.toInt() and 0xff) + 0x100).toString(16).substring(1) }
            return "${h.substring(0, 8)}-${h.substring(8, 12)}-${h.substring(12, 16)}-${h.substring(16, 20)}-${h.substring(20)}"
        }
    }
}
