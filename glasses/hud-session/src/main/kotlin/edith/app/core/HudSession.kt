package edith.app.core

import androidx.compose.ui.graphics.ImageBitmap
import edith.hud.Envelope
import edith.hud.FrameContent
import edith.hud.HudEvent
import edith.hud.HudEventEmitter
import edith.hud.HudJson
import edith.hud.HudLayout
import edith.hud.HudState
import edith.hud.InputCtx
import edith.hud.InputEvent
import edith.hud.Live
import edith.platform.PowerSample
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.long
import kotlinx.serialization.json.put

/** The microphone as the session sees it (AudioRecord on Android, a fake in tests, none in the emulator). */
interface MicControl {
    /** True from [open] to [close] (requested; the device work may still be in flight). */
    val isOpen: Boolean
    fun open()
    fun close()
    /**
     * Why the current open request failed (`RECORD_AUDIO not granted`, `AudioRecord init failed`):
     * [open] clears it, so it never carries an earlier press's failure (R2-3); null while the open is
     * in flight or after it succeeded, and kept after [close] for the HUD's MIC ERR.
     */
    val error: String? get() = null
    /** The AudioSource actually opened, for the debug overlay and logs. */
    val source: String? get() = null
}

/** Device facts the provisioning defaults depend on (GLS-10): the vendor touch slop and an X-only temple pad. */
data class DeviceDefaults(val slopPx: Float = 8f, val xOnlyPad: Boolean = false)

/**
 * Everything between the raw inputs, the companion link and the draw pass, free of Android types
 * so it runs in JVM tests and in the desktop emulator (S1):
 * - InputFsm outputs → `input.event`, `voice.session.start|stop`, mic arm/release, PTT pre-roll;
 * - `hud.state` in (latest wins, published with its receipt time), `sys.ping` ↔ `sys.pong` (RTT);
 * - binary `video.down/<asset>` / `video.crop/<alert>` → the latest-frame inset queue;
 * - `hud.event` from the draw pass only ([onFrameDrawn]) through hud-core's [HudEventEmitter];
 *   after every (re)connect the emitter is reset so visible card/alert/inset are re-announced (C105);
 * - `head.pose` 10 Hz and `glasses.telemetry` 1 Hz;
 * - diagnostics (GLS-4): [live] says why the companion is lost and whether the mic failed, [log]
 *   gets every FSM output, link close and the first bad `hud.state`, and `debug=true` adds an overlay.
 * Input, [tick] and [onFrameDrawn] run on one (UI) thread; the link callbacks on its own thread.
 */
class HudSession(
    cfg: AppConfig,
    private val mono: () -> Long,
    private val wall: () -> Long,
    private val mic: MicControl,
    private val device: Wire.Device,
    defaults: DeviceDefaults = DeviceDefaults(),
) : CompanionLink.Listener {
    @Volatile var cfg: AppConfig = cfg; private set
    @Volatile var transport: Transport? = null
    @Volatile var composition: Composition? = null
    /** level ('I' / 'W'), tag (`edith.input`, `edith.link`, `edith.mic`), message: logcat on the device. */
    @Volatile var log: (Char, String, String) -> Unit = { _, _, _ -> }

    var defaults: DeviceDefaults = defaults; private set
    val fsm = InputFsm(cfg.fsm(defaults.slopPx, defaults.xOnlyPad)) { currentCtx() }
    val pipe = PttAudioPipe(::sendAudio, wall, ringMs = ringMsFor(cfg))
    val fusion = HeadingFusion(declinationDeg = cfg.declinationDeg)
    val inset = LatestFrameQueue<Pair<JsonObject, ByteArray>>()
    val decodeMs = Window(64)
    private val emitter = HudEventEmitter(nowMs = wall) { e -> sendText("hud.event", HudJson.encodeToJsonElement(HudEvent.serializer(), e).jsonObject) }

    /** The latest valid `hud.state` and its receipt time, published as one value (read once per frame, GLS-12). */
    class Rx(val state: HudState, val rxMono: Long)
    @Volatile var rx: Rx? = null; private set
    val state: HudState? get() = rx?.state
    @Volatile var statesReceived = 0; private set
    /** `hud.state` messages that failed to decode or validate (schema drift); the first of each kind is logged. */
    @Volatile var stateErrors = 0; private set
    @Volatile private var lastStateError: String? = null
    @Volatile var lastRxMono: Long = 0; private set
    @Volatile private var openedMono: Long = 0
    @Volatile private var lastClose: Pair<Int, String>? = null
    @Volatile private var resetPending = false
    @Volatile var rttMs: Double? = null; private set
    @Volatile var lastFrame: FrameContent? = null; private set
    @Volatile var voiceSessionId: String? = null; private set
    private var voiceTrigger = ""
    @Volatile private var reconnectPending = false
    private var seq = 0L
    private var fpsWindowStart = 0L
    private var fpsFrames = 0L
    @Volatile var fps: Double = 0.0; private set
    /** The last few FSM outputs, newest last, for the debug overlay. */
    private val recent = ArrayDeque<String>()

    val connected: Boolean get() = transport?.connected == true

    fun reconfigure(c: AppConfig, d: DeviceDefaults = defaults) {
        cfg = c; defaults = d
        fsm.cfg = c.fsm(d.slopPx, d.xOnlyPad)
        pipe.ringMs = ringMsFor(c)
        fusion.declinationDeg = c.declinationDeg
    }

    // ------------------------------------------------------------------ link
    fun helloEnvelope(): String = Wire.envelope("sys.hello", Wire.hello(cfg, device, composition), cfg.src, nextSeq(), wall())

    override fun onOpen() { lastRxMono = mono(); openedMono = lastRxMono; lastClose = null; reconnectPending = true }

    override fun onText(raw: String) {
        lastRxMono = mono()
        val env = runCatching { HudJson.decodeFromString(Envelope.serializer(), raw) }.getOrNull() ?: return
        when (env.type) {
            "hud.state" -> runCatching { HudState.parse(env.body) }
                .onSuccess { rx = Rx(it, mono()); statesReceived++; lastStateError = null }
                .onFailure {
                    stateErrors++
                    val why = (it.message ?: it.javaClass.simpleName).lineSequence().first().take(160)
                    if (lastStateError == null) log('W', TAG_LINK, "hud.state rejected (#$stateErrors): $why")
                    lastStateError = why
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

    /** Link thread: remember why, and let the next UI [tick] close any press (GLS-15). */
    override fun onClosed(code: Int, reason: String) {
        lastClose = code to reason
        resetPending = true
        log('W', TAG_LINK, "closed $code $reason")
    }

    /**
     * Why the companion is lost, or null while it is fine (GLS-4): not provisioned, refused
     * (4401/4403), the socket's last close, or connected but without a valid `hud.state` for 3 s.
     */
    fun linkNote(now: Long, r: Rx? = rx): String? {
        if (!cfg.provisioned) return "NOT PROVISIONED"
        if (connected) {
            if (fresh(now, r)) return null
            return lastStateError?.let { "BAD HUD.STATE · $it" } ?: "NO HUD.STATE"
        }
        val (code, why) = lastClose ?: return null
        return if (code == 4401 || code == 4403) "AUTH REFUSED · $code $why" else "LINK $code $why"
    }

    /** A valid `hud.state` within 3 s (the companion heartbeats at 2 Hz), or a connection younger than that. */
    private fun fresh(now: Long, r: Rx?): Boolean =
        (r != null && now - r.rxMono <= HudLayout.COMPANION_LOST_MS) || now - openedMono <= HudLayout.COMPANION_LOST_MS

    // ------------------------------------------------------------------ draw pass (UI thread)
    /** Called by the compositor after each drawn frame with what it contained (C105). */
    fun onFrameDrawn(fc: FrameContent) {
        lastFrame = fc
        if (reconnectPending) { reconnectPending = false; emitter.onReconnect() }
        emitter.onFrameDrawn(fc)
        val now = mono()
        if (fpsWindowStart == 0L) fpsWindowStart = now
        fpsFrames++
        if (now - fpsWindowStart >= 1000) { fps = fpsFrames * 1000.0 / (now - fpsWindowStart); fpsFrames = 0; fpsWindowStart = now }
    }

    /** Glasses-local draw inputs for this frame (shared by the APK and the emulator). */
    fun live(now: Long, headingDeg: Double?, insetFrame: ImageBitmap?, r: Rx? = rx, extraDebug: List<String> = emptyList()): Live {
        val note = linkNote(now, r)
        return Live(
            headingDeg = headingDeg,
            sinceStateMs = if (r == null) 0 else now - r.rxMono,
            connected = connected && cfg.provisioned && (note == null),
            insetFrame = insetFrame,
            holdProgress = fsm.holdProgress(now),
            linkNote = note,
            micError = mic.error,
            debug = if (cfg.debug) debugLines(extraDebug) else emptyList(),
        )
    }

    private fun debugLines(extra: List<String>): List<String> {
        val f = fsm.cfg
        return listOf(
            "input ${cfg.inputSource} slop ${f.slopPx.toInt()} hold ${f.holdMs} gap ${f.tapGapMs} ptt ${cfg.ptt.wire}" +
                (if (f.rawVerticalSlides) "" else " y:sdk"),
            "mic ${mic.source ?: "-"}${mic.error?.let { " ERR $it" } ?: ""} · rtt ${rttMs?.toInt() ?: "-"} ms · bad states $stateErrors",
        ) + extra + listOf("fsm " + synchronized(recent) { recent.joinToString(" ") })
    }

    /** What was on screen (last drawn frame): captured by InputFsm at the first DOWN (C101). */
    fun currentCtx(): InputCtx = lastFrame?.let { InputCtx(proposal_id = it.cardRef, alert_id = it.alertRef) } ?: InputCtx()

    // ------------------------------------------------------------------ input
    fun touch(t: Touch) = apply(fsm.onTouch(t))
    fun key(down: Boolean, keyCode: Int, repeat: Int, downTime: Long) = apply(fsm.onKey(down, keyCode, repeat, downTime, mono()))
    fun classified(kind: edith.hud.InputKind) = apply(fsm.onClassified(kind, mono()))
    fun back() = sendInput(InputEvent(kind = edith.hud.InputKind.back, gesture_seq = 0, pointer_count = 0))

    /** ~50 Hz on the UI thread: PTT hold threshold and caps, toggle decision, link-loss reset, late mic failure. */
    fun tick() {
        if (resetPending) { resetPending = false; apply(fsm.reset("link")) }
        apply(fsm.onTick(mono()))
        abortOnMicError()
    }

    /**
     * A voice session whose mic open failed after it started (BT PTT opens the mic in the same batch
     * as `PttOpen`, and the open completes on the mic thread) gets no audio: it is stopped with reason
     * `mic_error`, which aborts (R2-3). The press itself goes on; its PttClose sends no second stop.
     */
    private fun abortOnMicError() {
        val sid = voiceSessionId ?: return
        val err = mic.error ?: return
        log('W', TAG_MIC, "PTT without a mic: $err")
        note("PTT<mic_error")
        sendText("voice.session.stop", Wire.voiceSession(sid, voiceTrigger, "mic_error"))
        voiceSessionId = null
        pipe.close()
        if (mic.isOpen) mic.close()
    }

    /** Activity pause: close any voice session, discard the ring, release the mic. */
    fun pause() { apply(fsm.reset("pause")); if (mic.isOpen) mic.close() }

    fun apply(outs: List<Out>) {
        for (o in outs) when (o) {
            is Out.Input -> { note("${o.event.kind}"); log('I', TAG_INPUT, "${o.event.kind} seq=${o.event.gesture_seq} n=${o.event.pointer_count}" +
                (o.event.held_ms?.let { " held=$it" } ?: "") + (o.event.duration_ms?.let { " dur=$it" } ?: "") +
                (o.event.ctx?.proposal_id?.let { " card=$it" } ?: "")); sendInput(o.event) }
            is Out.MicArm -> { pipe.arm(o.fromMs); if (!mic.isOpen) mic.open() }
            Out.MicRelease -> { if (pipe.state != PttAudioPipe.State.STREAMING) { pipe.release(); if (mic.isOpen) mic.close() } }
            is Out.PttOpen -> {
                if (!mic.isOpen) mic.open()
                val err = mic.error                    // this press's open only (R2-3); a late failure: abortOnMicError
                if (err != null) {                     // no audio will come: no voice session (GLS-4)
                    log('W', TAG_MIC, "PTT without a mic: $err")
                    pipe.release(); if (mic.isOpen) mic.close()
                    continue
                }
                val sid = java.util.UUID.randomUUID().toString()
                voiceSessionId = sid; voiceTrigger = o.trigger
                note("PTT>${o.trigger}")
                log('I', TAG_INPUT, "voice.session.start ${o.trigger} $sid")
                sendText("voice.session.start", Wire.voiceSession(sid, o.trigger))
                pipe.open()
            }
            is Out.PttClose -> {
                pipe.close()                            // drops the ring; frames after this are not sent
                voiceSessionId?.let {
                    note("PTT<${o.reason}")
                    log('I', TAG_INPUT, "voice.session.stop ${o.trigger} ${o.reason} (${if (InputFsm.submits(o.reason)) "submit" else "abort"})")
                    sendText("voice.session.stop", Wire.voiceSession(it, o.trigger, o.reason))
                }
                voiceSessionId = null
                if (mic.isOpen) mic.close()
            }
        }
    }

    private fun note(s: String) = synchronized(recent) { recent.addLast(s); while (recent.size > 6) recent.removeFirst() }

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
        return t.sendText(Wire.envelope(type, body, cfg.src, nextSeq(), wall()))
    }

    private fun sendAudio(h: JsonObject, payload: ByteArray) { transport?.takeIf { it.connected }?.sendBinary(BinFrame.pack(h, payload)) }

    companion object {
        const val TAG_INPUT = "edith.input"
        const val TAG_LINK = "edith.link"
        const val TAG_MIC = "edith.mic"

        /** 500 ms (C46); toggle mode keeps the ring through the 450 ms tap decision (C109). */
        fun ringMsFor(c: AppConfig): Int = if (c.ptt == PttMode.TOGGLE) maxOf(500, (c.holdMs + 450 + 100).toInt()) else 500
    }
}
