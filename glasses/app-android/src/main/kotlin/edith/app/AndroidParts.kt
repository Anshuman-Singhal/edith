package edith.app

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.BitmapFactory
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.media.AudioManager
import android.os.SystemClock
import android.util.Log
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.text.TextMeasurer
import androidx.compose.ui.text.font.Font
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.createFontFamilyResolver
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.LayoutDirection
import edith.app.core.AppConfig
import edith.app.core.HeadingFusion
import edith.app.core.HudSession
import edith.app.core.MicControl
import edith.app.core.PcmFrame
import edith.hud.HudText
import edith.platform.MicPort
import edith.platform.PcmStream
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlinx.serialization.json.jsonPrimitive

private const val TAG = "edith.hud"

/**
 * Provisioning store: intent extras → SharedPreferences "hud_config" (C76). Only the keys given are
 * stored (an empty extra removes one), so every other key follows the APK's defaults (R2-2); prefs
 * from an older schema are migrated once, on open ([AppConfig.migrate]).
 */
class ConfigStore(ctx: Context) {
    private val prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    init {
        val from = prefs.getInt(SCHEMA_KEY, 1)
        if (from < AppConfig.PREFS_SCHEMA) {
            val old = stored()
            val kept = AppConfig.migrate(old, from)
            write(kept)
            if (old.isNotEmpty()) Log.i(TAG, "prefs schema $from -> ${AppConfig.PREFS_SCHEMA}: kept ${kept.keys}, dropped ${old.keys - kept.keys}")
        }
    }

    private fun stored(): Map<String, String> = AppConfig.KEYS.mapNotNull { k -> prefs.getString(k, null)?.let { k to it } }.toMap()

    private fun write(m: Map<String, String>) =
        prefs.edit().clear().apply { m.forEach { (k, v) -> putString(k, v) }; putInt(SCHEMA_KEY, AppConfig.PREFS_SCHEMA) }.apply()

    fun load(): AppConfig = AppConfig.fromMap(stored())

    /** Stores the known extras that were given (any type, as strings) and returns the resulting config. */
    fun applyExtras(intent: Intent?): AppConfig {
        val ex = intent?.extras
        val given = linkedMapOf<String, String?>()
        if (ex != null) for (k in AppConfig.KEYS + "reset") {
            @Suppress("DEPRECATION") val v = ex.get(k)
            if (v != null) given[k] = v.toString()
        }
        if (given.isEmpty()) return load()
        val next = AppConfig.provision(stored(), given)
        write(next)
        return AppConfig.fromMap(next).also { Log.i(TAG, "provisioned ${it.redacted()} (stored ${next.keys})") }
    }

    companion object {
        const val PREFS = "hud_config"
        /** Int: the [AppConfig.PREFS_SCHEMA] these prefs follow (absent = 1). */
        const val SCHEMA_KEY = "prefs_schema"
    }
}

/** B612 from hud-core's assets (the same TTF the JVM target bundles), measured at Density(1). */
object AndroidHudText {
    fun create(ctx: Context): HudText {
        val family = FontFamily(Font("fonts/B612-Bold.ttf", ctx.assets))
        return HudText(TextMeasurer(createFontFamilyResolver(ctx), Density(1f), LayoutDirection.Ltr, 64), family)
    }
}

/**
 * AudioRecord 16 kHz mono PCM16 in 20 ms frames (voice §capture). Opened on single-pointer DOWN
 * and released on early UP / slide / second pointer / pause. All AudioRecord work (and the RayNeo
 * `audio_source_record` switch) runs on one background thread, never inside `dispatchTouchEvent`,
 * so a slow open cannot delay a STOP or let a tick promote a tap to PTT (GLS-5); [isOpen] is the
 * request. The voice mode is selected with `AudioManager.setParameters("audio_source_record=<v>")`
 * and reset with `=off` on release (string UNVERIFIED, T9); the AudioSource falls back
 * `mic_source` → VOICE_RECOGNITION → MIC through the platform's [MicPort] (S3).
 */
class AndroidMicControl(
    ctx: Context,
    private val port: MicPort,
    private val cfg: () -> AppConfig,
    private val sink: (PcmFrame) -> Unit,
) : MicControl {
    private val exec = Executors.newSingleThreadExecutor { r -> Thread(r, "edith-mic-ctl").apply { isDaemon = true } }
    private val perm = { ctx.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED }
    @Volatile private var wanted = false
    @Volatile private var stream: PcmStream? = null
    @Volatile var lastAudioParam: String? = null; private set
    @Volatile override var error: String? = null; private set
    @Volatile override var source: String? = null; private set
    /** The thread the last AudioRecord call ran on (tests: never the UI thread). */
    @Volatile var workerThread: String? = null; private set
    private val am = ctx.getSystemService(Context.AUDIO_SERVICE) as AudioManager

    override val isOpen: Boolean get() = wanted

    /** A new request: [error] is cleared, so it only ever describes this open (R2-3). */
    override fun open() { if (!wanted) { wanted = true; error = null; exec.execute(::doOpen) } }
    override fun close() { if (wanted) { wanted = false; exec.execute(::doClose) } }

    /** Waits for queued opens/closes (tests). */
    fun awaitIdle() { exec.submit {}.get(5, TimeUnit.SECONDS) }

    private fun param(v: String) {
        lastAudioParam = "audio_source_record=$v"
        runCatching { am.setParameters(lastAudioParam) }
    }

    private fun doOpen() {
        workerThread = Thread.currentThread().name
        if (!wanted || stream != null) return
        if (!perm()) { fail("RECORD_AUDIO not granted"); return }
        val c = cfg()
        if (c.audioSourceRecord.isNotBlank() && c.audioSourceRecord != "none") param(c.audioSourceRecord)
        var last: Throwable? = null
        val s = listOf(c.micSource, "VOICE_RECOGNITION", "MIC").distinct().firstNotNullOfOrNull { n ->
            runCatching { port.open(n, 16_000, 1).also { st -> runCatching { st.start() }.onFailure { st.close(); throw it } } }
                .onFailure { last = it }.getOrNull()
        } ?: run { fail("AudioRecord init failed: ${last?.message ?: "no source"}"); return }
        stream = s; error = null
        if (source != s.source) Log.i(HudSession.TAG_MIC, "mic open source=${s.source} rate=${s.actualRate} $lastAudioParam")
        source = s.source
        Thread({ loop(s) }, "edith-mic").apply { isDaemon = true; start() }
    }

    private fun fail(why: String) {
        if (error != why) Log.w(HudSession.TAG_MIC, "mic open failed: $why")
        error = why
    }

    private fun loop(s: PcmStream) {
        val frame = 320
        val buf = ShortArray(frame)
        while (stream === s) {
            var got = 0
            while (got < frame && stream === s) {
                val n = try { s.read(buf, got, frame - got) } catch (_: Throwable) { -1 }
                if (n < 0) return
                if (n == 0) { try { Thread.sleep(5) } catch (_: InterruptedException) { return } }
                got += n
            }
            if (stream !== s) return
            val now = SystemClock.uptimeMillis()
            val bytes = ByteArray(frame * 2)
            for (i in 0 until frame) { val v = buf[i].toInt(); bytes[2 * i] = v.toByte(); bytes[2 * i + 1] = (v shr 8).toByte() }
            runCatching { sink(PcmFrame(bytes, now - 20)) }
        }
    }

    private fun doClose() {
        workerThread = Thread.currentThread().name
        if (wanted) return                       // re-opened before this ran
        stream?.let { stream = null; runCatching { it.close() } }
        if (lastAudioParam != null && lastAudioParam != "audio_source_record=off") param("off")
    }
}

/**
 * Rotation-vector sensors → [HeadingFusion] (T8). `pose_remap` maps device axes before
 * `getOrientation`: `ar` = (AXIS_X, AXIS_Z), a display facing the wearer like a phone held up in
 * landscape (UNVERIFIED); `none`; or any `<a>,<b>` of x|-x|y|-y|z|-z (GLS-10).
 */
class PoseSensors(ctx: Context, private val fusion: HeadingFusion, private val remap: () -> String) : SensorEventListener {
    private val sm = ctx.getSystemService(Context.SENSOR_SERVICE) as SensorManager
    private val r = FloatArray(9)
    private val out = FloatArray(9)
    private val o = FloatArray(3)
    /** Which rotation sensors exist (`rv,game_rv`), for the debug overlay. */
    var sensorsFound = ""; private set

    fun start() {
        val rv = sm.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR)
        val game = sm.getDefaultSensor(Sensor.TYPE_GAME_ROTATION_VECTOR)
        sensorsFound = listOfNotNull(rv?.let { "rv" }, game?.let { "game_rv" }).joinToString(",").ifEmpty { "none" }
        rv?.let { sm.registerListener(this, it, SensorManager.SENSOR_DELAY_GAME) }
        game?.let { sm.registerListener(this, it, SensorManager.SENSOR_DELAY_GAME) }
    }

    fun stop() = sm.unregisterListener(this)

    override fun onSensorChanged(e: SensorEvent) {
        SensorManager.getRotationMatrixFromVector(r, e.values)
        val m = axes(remap())?.let { (x, y) -> SensorManager.remapCoordinateSystem(r, x, y, out); out } ?: r
        SensorManager.getOrientation(m, o)
        val az = Math.toDegrees(o[0].toDouble())
        val pitch = Math.toDegrees(o[1].toDouble())
        val roll = Math.toDegrees(o[2].toDouble())
        val t = SystemClock.uptimeMillis()
        when (e.sensor.type) {
            Sensor.TYPE_ROTATION_VECTOR -> {
                val acc = if (e.values.size > 4 && e.values[4] >= 0) Math.toDegrees(e.values[4].toDouble()) else null
                fusion.onRv(az, acc, t, pitch, roll)
            }
            Sensor.TYPE_GAME_ROTATION_VECTOR -> fusion.onGameRv(az, pitch, roll, t)
        }
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) {}

    companion object {
        private val AXIS = mapOf(
            "x" to SensorManager.AXIS_X, "-x" to SensorManager.AXIS_MINUS_X, "y" to SensorManager.AXIS_Y,
            "-y" to SensorManager.AXIS_MINUS_Y, "z" to SensorManager.AXIS_Z, "-z" to SensorManager.AXIS_MINUS_Z,
        )

        /** `pose_remap` → (X, Y) for remapCoordinateSystem, or null for `none` (AppConfig validated it). */
        fun axes(s: String): Pair<Int, Int>? = when (s) {
            "none" -> null
            "ar" -> SensorManager.AXIS_X to SensorManager.AXIS_Z
            else -> s.split(',').let { p -> AXIS[p.getOrNull(0)]?.let { a -> AXIS[p.getOrNull(1)]?.let { b -> a to b } } }
        }
    }
}

/**
 * Inset decoder (hud.md §6, §3.8 thermal): JPEG `video.down/<asset>` frames from the latest-frame
 * queue (older frames are dropped, never queued) are decoded off the UI thread. Thermal MODERATE
 * caps decoding at 5 fps; SEVERE and above stop it (HUD only).
 */
class InsetDecoder(private val session: HudSession, private val thermalLevel: () -> Int) {
    @Volatile var frame: ImageBitmap? = null; private set
    @Volatile var frameStream: String? = null; private set
    @Volatile private var running = false
    private var thread: Thread? = null
    private var lastDecodeMs = 0L

    fun start() {
        if (running) return
        running = true
        thread = Thread({ loop() }, "edith-inset").apply { isDaemon = true; start() }
    }

    fun stop() { running = false; thread?.interrupt(); thread = null }

    /** The decoded frame if it belongs to the inset currently on screen. */
    fun frameFor(stream: String?): ImageBitmap? = if (stream != null && stream == frameStream) frame else null

    private fun loop() {
        while (running) {
            val item = try { session.inset.take(250) } catch (_: InterruptedException) { return } ?: continue
            val (h, jpeg) = item
            val stream = h["stream"]?.jsonPrimitive?.content ?: continue
            val want = session.state?.inset?.stream
            if (stream != want) continue
            val level = thermalLevel()
            if (level >= 3) { frame = null; continue }
            val now = SystemClock.uptimeMillis()
            if (level == 2 && now - lastDecodeMs < 200) continue
            val t0 = System.nanoTime()
            val bmp = runCatching { BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size) }.getOrNull() ?: continue
            session.decodeMs.add((System.nanoTime() - t0) / 1e6)
            lastDecodeMs = now
            frame = bmp.asImageBitmap(); frameStream = stream
        }
    }
}
