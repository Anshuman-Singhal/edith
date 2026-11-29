package edith.app

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.ViewConfiguration
import android.view.WindowManager
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.graphics.drawscope.translate
import androidx.compose.ui.graphics.layer.GraphicsLayer
import androidx.compose.ui.graphics.layer.drawLayer
import androidx.compose.ui.graphics.rememberGraphicsLayer
import androidx.compose.ui.platform.ComposeView
import androidx.compose.ui.unit.IntSize
import edith.app.core.AppConfig
import edith.app.core.CompanionLink
import edith.app.core.HudSession
import edith.app.core.StereoCompositor
import edith.app.core.Touch
import edith.app.core.TouchAction
import edith.app.core.Wire
import edith.hud.FrameContent
import edith.hud.HudLayout
import edith.hud.HudRenderer
import edith.hud.InputKind
import edith.hud.Live
import edith.platform.Gesture
import edith.platform.GestureEvent
import kotlinx.coroutines.delay
import okhttp3.OkHttpClient
import java.util.concurrent.TimeUnit

/**
 * The HUD (D12, PLAN §3.8). Raw touches go to [edith.app.core.InputFsm] in [dispatchTouchEvent]
 * before anything else (C46); hud-core's renderer draws one 640×480 eye into a GraphicsLayer that
 * [StereoCompositor] places in the measured window slots (L5); `hud.event` comes from that draw
 * pass (C105). Provisioning: intent extras (see [AppConfig]) persisted in SharedPreferences.
 */
class HudActivity : HudHost() {
    lateinit var store: ConfigStore; private set
    lateinit var session: HudSession; private set
    lateinit var link: CompanionLink; private set
    lateinit var mic: AndroidMicControl; private set
    private lateinit var pose: PoseSensors
    private lateinit var decoder: InsetDecoder
    private lateinit var renderer: HudRenderer
    private val compositor = StereoCompositor(HudLayout.EYE_W, HudLayout.EYE_H)
    private val handler = Handler(Looper.getMainLooper())
    @Volatile var rawSeen = false; private set
    private var lastPose = 0L
    private var lastSlow = 0L
    private var clickSoundOff = false
    private var thermal = 0

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON or WindowManager.LayoutParams.FLAG_FULLSCREEN)
        store = ConfigStore(this)
        val cfg = store.applyExtras(intent)
        val slop = ViewConfiguration.get(this).scaledTouchSlop.toFloat()
        mic = AndroidMicControl(this, { session.cfg }) { session.pipe.onFrame(it) }
        session = HudSession(cfg, SystemClock::uptimeMillis, System::currentTimeMillis, mic,
            Wire.Device("${Build.MANUFACTURER} ${Build.MODEL}", Build.FINGERPRINT ?: "", Build.VERSION.SDK_INT), slop)
        val http = OkHttpClient.Builder().connectTimeout(3, TimeUnit.SECONDS).readTimeout(0, TimeUnit.MILLISECONDS).build()
        link = CompanionLink(http, { session.cfg.ws }, { session.helloEnvelope() }, session)
        session.transport = link
        pose = PoseSensors(this, session.fusion) { session.cfg.poseRemap }
        decoder = InsetDecoder(session) { thermal }
        renderer = HudRenderer(AndroidHudText.create(this))
        setContentView(ComposeView(this).apply { setContent { HudScreen(this@HudActivity) } })
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            runCatching { requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), 1) }
        }
        Log.i(TAG, "HudActivity ${Flavor.NAME} ${BuildConfig.GIT_REV} cfg=${cfg.redacted()}")
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        val old = session.cfg
        val c = store.applyExtras(intent)
        session.reconfigure(c)
        if (c.ws != old.ws || c.token != old.token || c.src != old.src) link.restart()
    }

    override fun onStart() { super.onStart(); link.start() }
    override fun onStop() { link.stop(); super.onStop() }

    override fun onResume() {
        super.onResume()
        pose.start(); decoder.start()
        handler.post(ticker)
    }

    override fun onPause() {
        handler.removeCallbacks(ticker)
        session.pause()                       // closes PTT, discards the ring, releases the mic
        if (mic.isOpen) mic.close()
        pose.stop(); decoder.stop()
        super.onPause()
    }

    override fun onDestroy() { link.shutdown(); super.onDestroy() }

    private val ticker = object : Runnable {
        override fun run() {
            val now = SystemClock.uptimeMillis()
            session.tick()
            val armed = session.fsm.pttOpen || mic.isOpen
            if (armed != clickSoundOff) { clickSoundOff = armed; Flavor.clickSound(this@HudActivity, session.cfg.clickSoundType, !armed) }
            if (now - lastPose >= 100) { lastPose = now; session.sendPose() }
            if (now - lastSlow >= 1000) {
                lastSlow = now
                val p = runCatching { platform.power.sample() }.getOrNull()
                thermal = Wire.thermalLevel(p?.thermalStatus)
                session.sendPing(); session.sendTelemetry(p)
                if (session.stale()) { Log.w(TAG, "link stale; reconnecting"); link.restart() }
            }
            handler.postDelayed(this, 20)
        }
    }

    // ------------------------------------------------------------------ input
    override fun dispatchTouchEvent(ev: MotionEvent): Boolean {
        runCatching {
            val src = session.cfg.inputSource
            if (src != "sdk") {
                rawSeen = true
                toTouch(ev)?.let { session.touch(it) }
            }
        }.onFailure { Log.w(TAG, "InputFsm: $it") }
        // The vendor classifier must never take the HUD down (it NPEs on events with no InputDevice).
        return try { super.dispatchTouchEvent(ev) } catch (e: RuntimeException) { Log.w(TAG, "host touch: $e"); true }
    }

    /** Vendor / generic classifier gestures: used only when no raw touch reaches us (input_source=sdk or auto without raw). */
    override fun onGesture(event: GestureEvent) {
        val useSdk = session.cfg.inputSource == "sdk" || (session.cfg.inputSource == "auto" && !rawSeen) || event.source == "key"
        if (!useSdk) return
        if (event.source != "key" && session.fsm.cfg.classifyTaps) session.reconfigure(session.cfg.copy(inputSource = "sdk"))
        val t = SystemClock.uptimeMillis()
        when (event.gesture) {
            Gesture.ACTION_DOWN -> if (event.source != "key") session.touch(Touch(TouchAction.DOWN, t, 1))
            Gesture.ACTION_UP -> if (event.source != "key") session.touch(Touch(TouchAction.UP, t, 1))
            else -> mapGesture(event.gesture)?.let { session.classified(it) }
        }
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        val c = session.cfg
        if (event.keyCode in c.btKeys) {
            session.key(event.action == KeyEvent.ACTION_DOWN, event.keyCode, event.repeatCount, event.downTime)
            return true
        }
        if (event.keyCode == KeyEvent.KEYCODE_BACK) {
            if (event.action == KeyEvent.ACTION_UP) session.back()
            return true
        }
        return super.dispatchKeyEvent(event)
    }

    // ------------------------------------------------------------------ draw pass
    /** One frame: record the eye once, draw it into each measured slot, then report what it contained. */
    fun drawHud(scope: DrawScope, layer: GraphicsLayer) = with(scope) {
        val s = session
        val st = s.state
        val comp = compositor.compose(size.width.toInt().coerceAtLeast(1), size.height.toInt().coerceAtLeast(1),
            StereoCompositor.parseMode(s.cfg.eyes), s.cfg.dx)
        s.composition = comp
        val now = SystemClock.uptimeMillis()
        val live = Live(
            // live heading only with an absolute reference; otherwise the companion's operator heading
            headingDeg = s.fusion.pose(now)?.takeIf { it.headingUncDeg < 90 }?.headingDeg,
            sinceStateMs = if (st == null) 0 else now - s.stateRxMono,
            connected = s.connected,
            insetFrame = decoder.frameFor(st?.inset?.stream),
            holdProgress = s.fsm.holdProgress(now),
        )
        drawRect(Color.Black)
        var fc = FrameContent()
        layer.record(size = IntSize(HudLayout.EYE_W, HudLayout.EYE_H)) {
            drawRect(Color.Black)
            fc = renderer.draw(this, st, live)
        }
        for (slot in comp.slots) translate(slot.x, slot.y) { scale(slot.scale, slot.scale, Offset.Zero) { drawLayer(layer) } }
        s.onFrameDrawn(fc)
    }

    companion object {
        private const val TAG = "edith.hud"

        fun toTouch(ev: MotionEvent): Touch? {
            val a = when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> TouchAction.DOWN
                MotionEvent.ACTION_POINTER_DOWN -> TouchAction.POINTER_DOWN
                MotionEvent.ACTION_MOVE -> TouchAction.MOVE
                MotionEvent.ACTION_POINTER_UP -> TouchAction.POINTER_UP
                MotionEvent.ACTION_UP -> TouchAction.UP
                MotionEvent.ACTION_CANCEL -> TouchAction.CANCEL
                else -> return null
            }
            return Touch(a, ev.eventTime, ev.pointerCount, ev.x, ev.y)
        }

        fun mapGesture(g: Gesture): InputKind? = when (g) {
            Gesture.TAP -> InputKind.tap
            Gesture.DOUBLE_TAP -> InputKind.double_tap
            Gesture.TRIPLE_TAP -> InputKind.triple_tap
            Gesture.SLIDE_FORWARD -> InputKind.slide_fwd
            Gesture.SLIDE_BACKWARD -> InputKind.slide_back
            Gesture.SLIDE_UP -> InputKind.slide_up
            Gesture.SLIDE_DOWN -> InputKind.slide_down
            else -> null   // LONG_PRESS / TWO_FINGER_*: system-timed, never used for PTT or confirm (C46)
        }
    }
}

@Composable
private fun HudScreen(a: HudActivity) {
    val layer = rememberGraphicsLayer()
    var frame by remember { mutableLongStateOf(0L) }
    LaunchedEffect(Unit) {
        while (true) { delay((1000L / a.session.cfg.fps).coerceAtLeast(33)); frame++ }   // ≤30 fps (vendor rule)
    }
    Canvas(Modifier.fillMaxSize()) {
        @Suppress("UNUSED_EXPRESSION") frame
        a.drawHud(this, layer)
    }
}
