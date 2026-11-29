package edith.emulator

import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameMillis
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEvent
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.type
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Window
import androidx.compose.ui.window.application
import androidx.compose.ui.window.rememberWindowState
import edith.hud.HeadPose
import edith.hud.HudClient
import edith.hud.HudEventEmitter
import edith.hud.HudJson
import edith.hud.HudJvm
import edith.hud.HudState
import edith.hud.HudStereoView
import edith.hud.InputCtx
import edith.hud.InputEvent
import edith.hud.InputKind
import edith.hud.Live
import edith.hud.clientHello
import io.ktor.client.HttpClient
import io.ktor.client.engine.okhttp.OkHttp
import io.ktor.client.plugins.websocket.WebSockets
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.jsonObject
import java.io.File
import kotlin.system.exitProcess

private fun mono() = System.nanoTime() / 1_000_000

/** `--key value` / `--flag` parsing. */
class Args(argv: Array<String>) {
    private val m = HashMap<String, String>()
    init {
        var i = 0
        while (i < argv.size) {
            val k = argv[i]
            if (i + 1 < argv.size && !argv[i + 1].startsWith("--")) { m[k] = argv[i + 1]; i += 2 } else { m[k] = ""; i++ }
        }
    }
    fun has(k: String) = k in m
    operator fun get(k: String) = m[k]
}

fun main(argv: Array<String>) {
    val a = Args(argv)
    val port = 7400 + (System.getenv("EDITH_PORT_BASE")?.toIntOrNull() ?: 0)
    val url = a["--connect"]?.takeIf { it.isNotEmpty() } ?: "ws://127.0.0.1:$port/v1/ws"
    val token = a["--token"] ?: System.getenv("EDITH_TOKEN") ?: ""
    when {
        a.has("--replay") -> exitProcess(replay(File(a["--replay"]!!), File(a["--out"] ?: "runs/emulator-replay"), a.has("--sbs") || !a.has("--eye-only")).let { if (it > 0) 0 else 1 })
        a.has("--headless") -> {
            val n = headlessConnect(url, token, (a["--duration"]?.toDouble() ?: 10.0), a["--out"]?.let(::File))
            exitProcess(if (n >= (a["--min-snapshots"]?.toInt() ?: 15)) 0 else 1)
        }
        else -> window(url, token, a["--heading"]?.toDouble() ?: 0.0, !a.has("--mono"))
    }
}

/** Parse one replay line: a bare HudState, a `hud.state` envelope, or `{"state": …, "since_ms": n}`. */
fun parseReplayLine(line: String): Pair<HudState, Long>? {
    if (line.isBlank()) return null
    val o = HudJson.parseToJsonElement(line).jsonObject
    return when {
        o["type"] != null && o["body"] != null -> if (o["type"].toString().trim('"') == "hud.state") HudState.parse(o.getValue("body")) to 0L else null
        o["state"] != null -> HudState.parse(o.getValue("state")) to (o["since_ms"]?.toString()?.toLong() ?: 0L)
        else -> HudState.parse(o) to 0L
    }
}

/** Headless replay (no companion): render each HudState line to PNG. Returns frames rendered. */
fun replay(jsonl: File, out: File, sbs: Boolean = true): Int {
    out.mkdirs()
    var n = 0
    jsonl.readLines().forEach { line ->
        val (st, since) = parseReplayLine(line) ?: return@forEach
        val (eye, _) = HudJvm.renderEye(st, Live(sinceStateMs = since))
        val name = "frame_%04d".format(n)
        HudJvm.writePng(eye, File(out, "$name.eye.png"))
        if (sbs) HudJvm.writePng(HudJvm.renderSbs(eye), File(out, "$name.sbs.png"))
        n++
    }
    println("emulator replay: rendered $n states from $jsonl into $out")
    return n
}

private fun httpClient() = HttpClient(OkHttp) { install(WebSockets) }

/**
 * Connect to the companion as role `emulator` for [durationS] and render a snapshot every 500 ms
 * (headless). hud.event is emitted from each snapshot's draw pass. Returns snapshots rendered with a state.
 */
fun headlessConnect(url: String, token: String, durationS: Double, out: File?): Int = runBlocking {
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    lateinit var client: HudClient
    val emitter = HudEventEmitter({ System.currentTimeMillis() }) { client.sendHudEvent(it) }
    client = HudClient(httpClient(), url, clientHello("emulator", token, "emulator-desktop"), ::mono,
        onConnected = { emitter.onReconnect() })
    client.start(scope)
    val end = mono() + (durationS * 1000).toLong()
    var n = 0
    while (mono() < end) {
        val st = client.state.value
        if (st != null) {
            val (eye, _) = HudJvm.renderEye(st, Live(sinceStateMs = mono() - client.stateReceivedAtMs, connected = client.connected.value), emitter)
            out?.let { HudJvm.writePng(eye, File(it, "snap_%04d.png".format(n))) }
            n++
        }
        delay(500)
    }
    println("emulator headless: ${client.statesReceived} hud.state received, $n snapshots rendered")
    scope.cancel()
    n
}

/** Interactive window: 1280×480 SBS (or 640×480 mono). Key map in hud.md §11. */
fun window(url: String, token: String, heading0: Double, sbs0: Boolean) = application {
    val scope = remember { CoroutineScope(SupervisorJob() + Dispatchers.IO) }
    var heading by remember { mutableStateOf(heading0) }
    var sbs by remember { mutableStateOf(sbs0) }
    var now by remember { mutableStateOf(mono()) }
    var holdStart by remember { mutableStateOf<Long?>(null) }
    var pttStart by remember { mutableStateOf<Long?>(null) }
    var pttSent by remember { mutableStateOf(false) }
    var gesture by remember { mutableStateOf(0L) }
    val holder = remember { arrayOfNulls<HudClient>(1) }
    val emitter = remember { HudEventEmitter({ System.currentTimeMillis() }) { holder[0]?.sendHudEvent(it) } }
    val client = remember {
        HudClient(httpClient(), url, clientHello("emulator", token, "emulator-desktop", sbs = sbs0), ::mono,
            onConnected = { emitter.onReconnect() }).also { holder[0] = it; it.start(scope) }
    }
    val st by client.state.collectAsState()
    val connected by client.connected.collectAsState()
    LaunchedEffect(Unit) {
        scope.launch {
            while (isActive) {
                client.sendPose(HeadPose(heading, 0.0, 0.0, ((heading % 360) + 360) % 360, 3.0, "scripted"))
                delay(100)
            }
        }
        while (true) withFrameMillis {
            now = mono()
            val p = pttStart
            if (p != null && !pttSent && now - p >= 300) { pttSent = true; send(client, InputKind.ptt_down, gesture, st, held = now - p) }
        }
    }
    fun ctx() = InputCtx(st?.proposal?.proposal_id, st?.alert?.alert_id)
    fun gestureKey(kind: InputKind, pointers: Int = 1) { gesture++; client.sendInput(InputEvent(kind, gesture, pointers, ctx = ctx())) }
    fun onKey(e: KeyEvent): Boolean {
        val down = e.type == KeyEventType.KeyDown
        when (e.key) {
            Key.Spacebar -> if (down && pttStart == null) { gesture++; pttStart = mono(); pttSent = false }
                else if (!down) { if (pttSent) send(client, InputKind.ptt_up, gesture, st); pttStart = null }
            Key.H -> if (down && holdStart == null) { gesture++; holdStart = mono() } else if (!down) {
                holdStart?.let { client.sendInput(InputEvent(InputKind.two_finger_hold, gesture, 2, duration_ms = mono() - it, ctx = ctx())) }
                holdStart = null
            }
            Key.T -> if (down) gestureKey(InputKind.tap)
            Key.D -> if (down) gestureKey(InputKind.double_tap)
            Key.X -> if (down) gestureKey(InputKind.triple_tap)
            Key.LeftBracket -> if (down) gestureKey(InputKind.slide_back)
            Key.RightBracket -> if (down) gestureKey(InputKind.slide_fwd)
            Key.PageDown -> if (down) gestureKey(InputKind.slide_down)
            Key.PageUp -> if (down) gestureKey(InputKind.slide_up)
            Key.Backspace -> if (down) gestureKey(InputKind.back, 0)
            Key.DirectionLeft -> if (down) heading -= 5.0
            Key.DirectionRight -> if (down) heading += 5.0
            Key.M -> if (down) sbs = !sbs
            else -> return false
        }
        return true
    }
    Window(
        onCloseRequest = { scope.cancel(); exitApplication() }, title = "E.D.I.T.H. HUD emulator",
        state = rememberWindowState(width = (if (sbs0) 1280 else 640).dp, height = 480.dp), onKeyEvent = ::onKey,
    ) {
        val live = Live(
            headingDeg = ((heading % 360) + 360) % 360, sinceStateMs = now - client.stateReceivedAtMs, connected = connected,
            holdProgress = holdStart?.let { ((now - it) / 1000f).coerceAtMost(1f) },
        )
        HudStereoView(HudJvm.renderer, st, live, sbs, emitter)
    }
}

private fun send(client: HudClient, kind: InputKind, gesture: Long, st: HudState?, held: Long? = null) =
    client.sendInput(InputEvent(kind, gesture, if (kind == InputKind.ptt_up) 0 else 1, held_ms = held,
        ctx = InputCtx(st?.proposal?.proposal_id, st?.alert?.alert_id)))
