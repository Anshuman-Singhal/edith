package edith.emulator

import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameMillis
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.type
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Window
import androidx.compose.ui.window.application
import androidx.compose.ui.window.rememberWindowState
import edith.app.core.AppConfig
import edith.app.core.CompanionLink
import edith.app.core.HudSession
import edith.app.core.MicControl
import edith.app.core.Pose
import edith.app.core.StereoCompositor
import edith.app.core.Touch
import edith.app.core.TouchAction
import edith.app.core.Wire
import edith.hud.HudGeo
import edith.hud.HudJson
import edith.hud.HudJvm
import edith.hud.HudLayout
import edith.hud.HudState
import edith.hud.HudStereoView
import edith.hud.Live
import edith.hud.StereoFrame
import kotlinx.serialization.json.jsonObject
import okhttp3.OkHttpClient
import java.io.File
import java.util.concurrent.TimeUnit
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

/** The emulator has no microphone: PTT sends `voice.session.start|stop` and no audio. */
object NoMic : MicControl {
    override val isOpen = false
    override fun open() {}
    override fun close() {}
}

/** Emulator keys (hud.md §11.3); the window maps Compose keys onto these. */
enum class EmuKey { SPACE, H, T, D, X, SLIDE_BACK, SLIDE_FWD, SLIDE_DOWN, SLIDE_UP, BACK, YAW_LEFT, YAW_RIGHT, TOGGLE_EYES }

/**
 * The APK's session on the desktop (S1, GLS-9): [HudSession] + OkHttp [CompanionLink] + InputFsm,
 * role `emulator`. Keys become raw touches for InputFsm (Space hold = one pointer held, H = two
 * pointers), so ctx, gesture_seq, PTT timing, reconnect re-emission and `sys.ping` answers are
 * the shipped code's. Touches go in on the caller's (UI) thread, like `dispatchTouchEvent`.
 */
class Emulator(url: String, token: String, sbs: Boolean = true, var headingDeg: Double = 0.0) {
    val session = HudSession(
        AppConfig(ws = url, token = token, eyes = if (sbs) "sbs" else "mono", src = "emulator-01"),
        ::mono, System::currentTimeMillis, NoMic, Wire.Device("emulator-desktop", "edith/emulator", 0, role = "emulator"),
    )
    private val compositor = StereoCompositor(HudLayout.EYE_W, HudLayout.EYE_H)
    private val http = OkHttpClient.Builder().connectTimeout(3, TimeUnit.SECONDS).readTimeout(0, TimeUnit.MILLISECONDS).build()
    val link = CompanionLink(http, { session.cfg.ws }, { session.helloEnvelope() }, session)
    private val held = HashSet<EmuKey>()
    private var lastPose = 0L
    private var lastSlow = 0L

    init {
        session.transport = link
        session.composition = compositor.compose(if (sbs) 1280 else 640, 480)   // the hello's display before the first frame
    }

    fun start() = link.start()
    fun stop() { link.shutdown(); http.dispatcher.executorService.shutdown() }

    /** ~50 Hz from the UI loop: InputFsm hold/toggle timers, scripted `head.pose` 10 Hz, `sys.ping` 1 Hz. */
    fun tick() {
        val now = mono()
        session.tick()
        if (now - lastPose >= 100) {
            lastPose = now
            val h = HudGeo.wrap360(headingDeg)
            session.sendText("head.pose", Wire.headPose(Pose(h, 0.0, 0.0, h, 3.0, "scripted")))
        }
        if (now - lastSlow >= 1000) { lastSlow = now; session.sendPing() }
    }

    fun frame(size: Size): StereoFrame {
        val comp = compositor.compose(size.width.toInt().coerceAtLeast(1), size.height.toInt().coerceAtLeast(1),
            StereoCompositor.parseMode(session.cfg.eyes), session.cfg.dx)
        session.composition = comp
        val r = session.rx
        return StereoFrame(r?.state, session.live(mono(), HudGeo.wrap360(headingDeg), null, r), comp.slots)
    }

    private fun touch(a: TouchAction, t: Long, n: Int, x: Float = CX, y: Float = CY) = session.touch(Touch(a, t, n, x, y))

    /** [k] taps of 40 ms, 80 ms apart, ending now (event times in the past, as a real queue would deliver them). */
    private fun taps(k: Int) {
        var t = mono() - 80L * k
        repeat(k) { touch(TouchAction.DOWN, t, 1); touch(TouchAction.UP, t + 40, 1); t += 80 }
    }

    private fun slide(dx: Float, dy: Float) {
        val t = mono() - 150
        touch(TouchAction.DOWN, t, 1); touch(TouchAction.MOVE, t + 60, 1, CX + dx / 2, CY + dy / 2); touch(TouchAction.UP, t + 120, 1, CX + dx, CY + dy)
    }

    /** One key transition; auto-repeat downs are ignored. */
    fun key(k: EmuKey, down: Boolean) {
        if (down && !held.add(k)) return
        if (!down && !held.remove(k)) return
        val now = mono()
        when (k) {
            EmuKey.SPACE -> touch(if (down) TouchAction.DOWN else TouchAction.UP, now, 1)
            EmuKey.H -> if (down) { touch(TouchAction.DOWN, now, 1); touch(TouchAction.POINTER_DOWN, now, 2, CX + 40) }
                else { touch(TouchAction.POINTER_UP, now, 2, CX + 40); touch(TouchAction.UP, now, 1) }
            EmuKey.T -> if (down) taps(1)
            EmuKey.D -> if (down) taps(2)
            EmuKey.X -> if (down) taps(3)
            EmuKey.SLIDE_FWD -> if (down) slide(SLIDE_PX, 0f)
            EmuKey.SLIDE_BACK -> if (down) slide(-SLIDE_PX, 0f)
            EmuKey.SLIDE_DOWN -> if (down) slide(0f, SLIDE_PX)
            EmuKey.SLIDE_UP -> if (down) slide(0f, -SLIDE_PX)
            EmuKey.BACK -> if (down) session.back()
            EmuKey.YAW_LEFT -> if (down) headingDeg -= 5.0
            EmuKey.YAW_RIGHT -> if (down) headingDeg += 5.0
            EmuKey.TOGGLE_EYES -> if (down) session.reconfigure(session.cfg.copy(eyes = if (session.cfg.eyes == "mono") "sbs" else "mono"))
        }
    }

    companion object {
        private const val CX = 320f
        private const val CY = 240f
        private const val SLIDE_PX = 120f

        fun keyOf(k: Key): EmuKey? = when (k) {
            Key.Spacebar -> EmuKey.SPACE; Key.H -> EmuKey.H; Key.T -> EmuKey.T; Key.D -> EmuKey.D; Key.X -> EmuKey.X
            Key.LeftBracket -> EmuKey.SLIDE_BACK; Key.RightBracket -> EmuKey.SLIDE_FWD
            Key.PageDown -> EmuKey.SLIDE_DOWN; Key.PageUp -> EmuKey.SLIDE_UP; Key.Backspace -> EmuKey.BACK
            Key.DirectionLeft -> EmuKey.YAW_LEFT; Key.DirectionRight -> EmuKey.YAW_RIGHT; Key.M -> EmuKey.TOGGLE_EYES
            else -> null
        }
    }
}

/**
 * Connect to the companion as role `emulator` for [durationS] and render a snapshot every 500 ms
 * (headless), ticking the session at 50 Hz; hud.event comes from each snapshot's draw pass.
 * [script] runs on the loop thread once per tick (tests drive keys through it). Returns snapshots
 * rendered with a state.
 */
fun headlessConnect(url: String, token: String, durationS: Double, out: File?, script: (Emulator, Long) -> Unit = { _, _ -> }): Int {
    val emu = Emulator(url, token)
    emu.start()
    val t0 = mono()
    val end = t0 + (durationS * 1000).toLong()
    var n = 0
    var nextSnap = t0
    try {
        while (mono() < end) {
            emu.tick()
            script(emu, mono() - t0)
            if (mono() >= nextSnap) {
                nextSnap += 500
                val r = emu.session.rx
                if (r != null) {
                    val (eye, fc) = HudJvm.renderEye(r.state, emu.session.live(mono(), null, null, r))
                    emu.session.onFrameDrawn(fc)
                    out?.let { HudJvm.writePng(eye, File(it, "snap_%04d.png".format(n))) }
                    n++
                }
            }
            Thread.sleep(20)
        }
    } finally { emu.stop() }
    println("emulator headless: ${emu.session.statesReceived} hud.state received, $n snapshots rendered")
    return n
}

/** Interactive window: 1280×480 SBS (or 640×480 mono). Key map in hud.md §11.3. */
fun window(url: String, token: String, heading0: Double, sbs0: Boolean) = application {
    val emu = remember { Emulator(url, token, sbs0, heading0).also { it.start() } }
    var frame by remember { mutableLongStateOf(0L) }
    LaunchedEffect(Unit) { while (true) withFrameMillis { emu.tick(); frame++ } }
    Window(
        onCloseRequest = { emu.stop(); exitApplication() }, title = "E.D.I.T.H. HUD emulator",
        state = rememberWindowState(width = (if (sbs0) 1280 else 640).dp, height = 480.dp),
        onKeyEvent = { e ->
            val k = Emulator.keyOf(e.key)
            if (k != null && (e.type == KeyEventType.KeyDown || e.type == KeyEventType.KeyUp)) { emu.key(k, e.type == KeyEventType.KeyDown); true } else false
        },
    ) {
        HudStereoView(HudJvm.renderer, { size: Size -> @Suppress("UNUSED_EXPRESSION") frame; emu.frame(size) }, emu.session::onFrameDrawn)
    }
}
