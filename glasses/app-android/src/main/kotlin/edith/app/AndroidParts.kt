package edith.app

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.BitmapFactory
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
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
import edith.platform.generic.AndroidMic
import kotlinx.serialization.json.jsonPrimitive

private const val TAG = "edith.hud"

/** Provisioning store: intent extras → SharedPreferences "hud_config" (C76). */
class ConfigStore(ctx: Context) {
    private val prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun load(): AppConfig = AppConfig.fromMap(AppConfig.KEYS.associateWith { prefs.getString(it, null) })

    /** Merges any known extras (any type, stored as strings), persists, and returns the result. */
    fun applyExtras(intent: Intent?): AppConfig {
        val ex = intent?.extras
        val given = linkedMapOf<String, String?>()
        if (ex != null) for (k in AppConfig.KEYS + "reset") {
            @Suppress("DEPRECATION") val v = ex.get(k)
            if (v != null) given[k] = v.toString()
        }
        val cfg = AppConfig.merge(AppConfig.KEYS.associateWith { prefs.getString(it, null) }, given)
        if (given.isNotEmpty()) {
            val e = prefs.edit()
            if (given["reset"] != null) e.clear()
            cfg.toMap().forEach { (k, v) -> e.putString(k, v) }
            e.apply()
            Log.i(TAG, "provisioned ${cfg.redacted()}")
        }
        return cfg
    }

    companion object { const val PREFS = "hud_config" }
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
 * and released on early UP / slide / second pointer / pause. The RayNeo voice mode is selected with
 * `AudioManager.setParameters("audio_source_record=<v>")` and reset with `=off` on release
 * (string UNVERIFIED, T9); the AudioSource falls back VOICE_RECOGNITION → MIC.
 */
class AndroidMicControl(
    private val ctx: Context,
    private val cfg: () -> AppConfig,
    private val sink: (PcmFrame) -> Unit,
) : MicControl {
    @Volatile private var rec: AudioRecord? = null
    @Volatile private var thread: Thread? = null
    @Volatile var lastAudioParam: String? = null; private set
    @Volatile var opens = 0; private set
    @Volatile var lastError: String? = null; private set
    private val am = ctx.getSystemService(Context.AUDIO_SERVICE) as AudioManager

    override val isOpen: Boolean get() = rec != null

    private fun param(v: String) {
        lastAudioParam = "audio_source_record=$v"
        runCatching { am.setParameters(lastAudioParam) }
    }

    @SuppressLint("MissingPermission")
    override fun open() {
        if (rec != null) return
        if (ctx.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            lastError = "RECORD_AUDIO not granted"; return
        }
        val c = cfg()
        val mode = c.audioSourceRecord
        if (mode.isNotBlank() && mode != "none") param(mode)
        val rate = 16_000
        val frame = rate / 50
        val min = AudioRecord.getMinBufferSize(rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val names = listOf(c.micSource, "VOICE_RECOGNITION", "MIC").distinct()
        var r: AudioRecord? = null
        for (n in names) {
            val src = AndroidMic.SOURCES[n] ?: continue
            r = runCatching { AudioRecord(src, rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, maxOf(min, frame * 2 * 8)) }
                .getOrNull()?.takeIf { it.state == AudioRecord.STATE_INITIALIZED } ?: continue
            break
        }
        if (r == null) { lastError = "AudioRecord init failed"; return }
        runCatching { r.startRecording() }.onFailure { lastError = it.toString(); r.release(); return }
        rec = r; opens++
        thread = Thread({ loop(r, frame) }, "edith-mic").apply { isDaemon = true; start() }
    }

    private fun loop(r: AudioRecord, frame: Int) {
        val buf = ShortArray(frame)
        while (rec === r) {
            var got = 0
            while (got < frame && rec === r) {
                val n = try { r.read(buf, got, frame - got) } catch (_: Throwable) { -1 }
                if (n < 0) return
                if (n == 0) { try { Thread.sleep(5) } catch (_: InterruptedException) { return } }
                got += n
            }
            if (rec !== r) return
            val now = SystemClock.uptimeMillis()
            val bytes = ByteArray(frame * 2)
            for (i in 0 until frame) { val v = buf[i].toInt(); bytes[2 * i] = v.toByte(); bytes[2 * i + 1] = (v shr 8).toByte() }
            runCatching { sink(PcmFrame(bytes, now - 20)) }
        }
    }

    override fun close() {
        val r = rec ?: return
        rec = null
        runCatching { r.stop() }
        runCatching { r.release() }
        thread = null
        param("off")
    }
}

/**
 * Rotation-vector sensors → [HeadingFusion] (T8). `pose_remap=ar` remaps the device axes for a
 * display facing the wearer (AXIS_X, AXIS_Z), like a phone held up in landscape (UNVERIFIED).
 */
class PoseSensors(ctx: Context, private val fusion: HeadingFusion, private val remap: () -> String) : SensorEventListener {
    private val sm = ctx.getSystemService(Context.SENSOR_SERVICE) as SensorManager
    private val r = FloatArray(9)
    private val out = FloatArray(9)
    private val o = FloatArray(3)
    var sensorsFound = ""; private set

    fun start() {
        val rv = sm.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR)
        val game = sm.getDefaultSensor(Sensor.TYPE_GAME_ROTATION_VECTOR)
        sensorsFound = listOfNotNull(rv?.let { "rv" }, game?.let { "game_rv" }).joinToString(",")
        rv?.let { sm.registerListener(this, it, SensorManager.SENSOR_DELAY_GAME) }
        game?.let { sm.registerListener(this, it, SensorManager.SENSOR_DELAY_GAME) }
    }

    fun stop() = sm.unregisterListener(this)

    override fun onSensorChanged(e: SensorEvent) {
        SensorManager.getRotationMatrixFromVector(r, e.values)
        val m = if (remap() == "ar") { SensorManager.remapCoordinateSystem(r, SensorManager.AXIS_X, SensorManager.AXIS_Z, out); out } else r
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
}

/**
 * Inset decoder (hud.md §6, §3.8 thermal): JPEG `video.down/<asset>` frames from the latest-frame
 * queue (older frames are dropped, never queued) are decoded off the UI thread. Thermal MODERATE
 * caps decoding at 5 fps; SEVERE and above stop it (HUD only).
 */
class InsetDecoder(private val session: HudSession, private val thermalLevel: () -> Int) {
    @Volatile var frame: ImageBitmap? = null; private set
    @Volatile var frameStream: String? = null; private set
    @Volatile var decoded = 0L; private set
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
            frame = bmp.asImageBitmap(); frameStream = stream; decoded++
        }
    }
}
