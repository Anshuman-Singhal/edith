package edith.app.core

import edith.hud.Envelope
import edith.hud.FrameContent
import edith.hud.HudEvent
import edith.hud.HudEventEmitter
import edith.hud.HudJson
import edith.hud.HudState
import edith.hud.InputCtx
import edith.hud.InputEvent
import edith.hud.Live
import androidx.compose.ui.graphics.ImageBitmap
import edith.platform.PowerSample
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.long
import kotlinx.serialization.json.put

/** The microphone as the session sees it (AudioRecord on Android, a fake in tests). */
interface MicControl {
    val isOpen: Boolean
    fun open()
    fun close()
}

/**
 * Everything between the raw inputs, the companion link and the draw pass, free of Android types
 * so it runs in JVM tests:
 * - InputFsm outputs → `input.event`, `voice.session.start|stop`, mic arm/release, PTT pre-roll;
 * - `hud.state` in (latest wins, receipt time kept for countdowns), `sys.ping` ↔ `sys.pong` (RTT);
 * - binary `video.down/<asset>` / `video.crop/<alert>` → the latest-frame inset queue;
 * - `hud.event` from the draw pass only ([onFrameDrawn]) through hud-core's [HudEventEmitter];
 *   after every (re)connect the emitter is reset so visible card/alert/inset are re-announced (C105);
 * - `head.pose` 10 Hz and `glasses.telemetry` 1 Hz.
 */
class HudSession(
    cfg: AppConfig,
    private val mono: () -> Long,
    private val wall: () -> Long,
    private val mic: MicControl,
    private val device: Wire.Device,
    slopDefault: Float = 8f,
) : CompanionLink.Listener {
    @Volatile var cfg: AppConfig = cfg; private set
    @Volatile var transport: Transport? = null
    @Volatile var composition: Composition? = null

    val fsm = InputFsm(cfg.fsm(slopDefault)) { currentCtx() }
    private var slopDefault = slopDefault
    val pipe = PttAudioPipe(::sendAudio, wall, ringMs = ringMsFor(cfg))
    val fusion = HeadingFusion(declinationDeg = cfg.declinationDeg)
    val inset = LatestFrameQueue<Pair<JsonObject, ByteArray>>()
    val decodeMs = Window(64)
    private val emitter = HudEventEmitter(nowMs = wall) { e -> sendText("hud.event", HudJson.encodeToJsonElement(HudEvent.serializer(), e).jsonObject) }

    /** The latest `hud.state` and its receipt time, published as one value (read once per frame). */
    class Rx(val state: HudState, val rxMono: Long)
    @Volatile var rx: Rx? = null; private set
    val state: HudState? get() = rx?.state
    @Volatile var statesReceived = 0; private set
    @Volatile var lastRxMono: Long = 0; private set
    @Volatile var rttMs: Double? = null; private set
    @Volatile var lastFrame: FrameContent? = null; private set
    @Volatile var voiceSessionId: String? = null; private set
    @Volatile private var reconnectPending = false
    private var seq = 0L
    private var framesDrawn = 0L
    private var fpsWindowStart = 0L
    private var fpsFrames = 0L
    @Volatile var fps: Double = 0.0; private set
    /** Every text message sent (type), newest last; for the debug overlay and tests. */
    val sentTypes = java.util.concurrent.ConcurrentLinkedDeque<String>()

    val connected: Boolean get() = transport?.connected == true

    fun reconfigure(c: AppConfig, slop: Float = slopDefault) {
        cfg = c; slopDefault = slop
        fsm.cfg = c.fsm(slop)
        pipe.ringMs = ringMsFor(c)
        fusion.declinationDeg = c.declinationDeg
    }

    // ------------------------------------------------------------------ link
    fun helloEnvelope(): String = Wire.envelope("sys.hello", Wire.hello(cfg, device, composition), cfg.src, nextSeq(), wall())

    override fun onOpen() { lastRxMono = mono(); reconnectPending = true }

    override fun onText(raw: String) {
        lastRxMono = mono()
        val env = runCatching { HudJson.decodeFromString(Envelope.serializer(), raw) }.getOrNull() ?: return
        when (env.type) {
            "hud.state" -> runCatching { HudState.parse(env.body) }.getOrNull()?.let {
                rx = Rx(it, mono()); statesReceived++
            }
            "sys.ping" -> {
                val t0 = env.body["t0_ms"]?.jsonPrimitive?.long ?: return
                val t1 = wall()
                sendText("sys.pong", buildJsonObject { put("t0_ms", t0); put("t1_ms", t1); put("t2_ms", wall()) })
            }
            "sys.pong" -> {
                val t0 = env.body["t0_ms"]?.jsonPrimitive?.long ?: return
                rttMs = (wall() - t0).coerceAtLeast(0).toDouble()
            }
        }
    }

    override fun onBinary(b: ByteArray) {
        lastRxMono = mono()
        val (h, payload) = runCatching { BinFrame.unpack(b) }.getOrNull() ?: return
        val stream = h["stream"]?.jsonPrimitive?.content ?: return
        if (stream.startsWith("video.down/") || stream.startsWith("video.crop/")) inset.offer(h to payload)
    }

    override fun onClosed(code: Int, reason: String) {}

    // ------------------------------------------------------------------ draw pass (UI thread)
    /** Called by the compositor after each drawn frame with what it contained (C105). */
    fun onFrameDrawn(fc: FrameContent) {
        lastFrame = fc
        if (reconnectPending) { reconnectPending = false; emitter.onReconnect() }
        emitter.onFrameDrawn(fc)
        val now = mono()
        if (fpsWindowStart == 0L) fpsWindowStart = now
        fpsFrames++; framesDrawn++
        if (now - fpsWindowStart >= 1000) { fps = fpsFrames * 1000.0 / (now - fpsWindowStart); fpsFrames = 0; fpsWindowStart = now }
    }

    /** Glasses-local draw inputs for this frame (shared by the APK and the emulator). */
    fun live(now: Long, headingDeg: Double?, insetFrame: ImageBitmap?, r: Rx? = rx): Live = Live(
        headingDeg = headingDeg,
        sinceStateMs = if (r == null) 0 else now - r.rxMono,
        connected = connected,
        insetFrame = insetFrame,
        holdProgress = fsm.holdProgress(now),
    )

    /** What was on screen (last drawn frame): captured by InputFsm at the first DOWN (C101). */
    fun currentCtx(): InputCtx = lastFrame?.let { InputCtx(proposal_id = it.cardRef, alert_id = it.alertRef) } ?: InputCtx()

    // ------------------------------------------------------------------ input
    fun touch(t: Touch) = apply(fsm.onTouch(t))
    fun key(down: Boolean, keyCode: Int, repeat: Int, downTime: Long) = apply(fsm.onKey(down, keyCode, repeat, downTime, mono()))
    fun classified(kind: edith.hud.InputKind) = apply(fsm.onClassified(kind, mono()))
    fun back() = sendInput(InputEvent(kind = edith.hud.InputKind.back, gesture_seq = 0, pointer_count = 0))

    /** ~50 Hz: PTT hold threshold, toggle decision/cap, link watchdog. */
    fun tick() {
        val now = mono()
        apply(fsm.onTick(now))
    }

    /** Activity pause: close any voice session, discard the ring, release the mic. */
    fun pause() { apply(fsm.reset("pause")); if (mic.isOpen) mic.close() }

    fun apply(outs: List<Out>) {
        for (o in outs) when (o) {
            is Out.Input -> sendInput(o.event)
            is Out.MicArm -> { pipe.arm(o.fromMs); if (!mic.isOpen) runCatching { mic.open() } }
            Out.MicRelease -> { if (pipe.state != PttAudioPipe.State.STREAMING) { pipe.release(); if (mic.isOpen) mic.close() } }
            is Out.PttOpen -> {
                val sid = java.util.UUID.randomUUID().toString()
                voiceSessionId = sid
                sendText("voice.session.start", Wire.voiceSession(sid, o.trigger))
                pipe.open()
            }
            is Out.PttClose -> {
                pipe.close()
                voiceSessionId?.let { sendText("voice.session.stop", Wire.voiceSession(it, o.trigger, o.reason)) }
                voiceSessionId = null
                if (mic.isOpen) mic.close()
            }
        }
    }

    // ------------------------------------------------------------------ periodic
    fun sendPing() = sendText("sys.ping", buildJsonObject { put("t0_ms", wall()) })

    fun sendPose(): Boolean { val p = fusion.pose(mono()) ?: return false; return sendText("head.pose", Wire.headPose(p)) }

    fun sendTelemetry(power: PowerSample?) = sendText("glasses.telemetry", Wire.telemetry(power, fps, decodeMs.p95(), rttMs))

    /** True when the socket looks dead (no traffic for [ms]); the companion sends ≥2 Hz. */
    fun stale(ms: Long = 5000): Boolean = connected && mono() - lastRxMono > ms

    // ------------------------------------------------------------------ send
    private fun nextSeq(): Long = synchronized(this) { seq++ }

    fun sendInput(e: InputEvent) = sendText("input.event", HudJson.encodeToJsonElement(InputEvent.serializer(), e).jsonObject)

    fun sendText(type: String, body: JsonObject): Boolean {
        val t = transport ?: return false
        if (!t.connected) return false
        val ok = t.sendText(Wire.envelope(type, body, cfg.src, nextSeq(), wall()))
        if (ok) { sentTypes.addLast(type); while (sentTypes.size > 64) sentTypes.pollFirst() }
        return ok
    }

    private fun sendAudio(h: JsonObject, payload: ByteArray) { transport?.takeIf { it.connected }?.sendBinary(BinFrame.pack(h, payload)) }

    companion object {
        /** 500 ms (C46); toggle mode keeps the ring through the 450 ms tap decision (C109). */
        fun ringMsFor(c: AppConfig): Int = if (c.ptt == PttMode.TOGGLE) maxOf(500, (c.holdMs + 450 + 100).toInt()) else 500
    }
}
