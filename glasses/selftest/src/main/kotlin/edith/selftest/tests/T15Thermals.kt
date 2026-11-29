package edith.selftest.tests

import android.graphics.Canvas
import android.os.SystemClock
import android.util.Size
import edith.selftest.CameraRig
import edith.selftest.Screen
import edith.selftest.SelfTestActivity
import edith.selftest.proto.J
import edith.selftest.proto.Status
import java.io.File

/**
 * T15 thermals: phase A = HUD (animated) + audio capture for `t15_s` (default 1200 s); phase B
 * adds the camera at 720p for `t15_cam_s` (default 600 s) to time the camera thermal onset.
 * Logs thermal status, headroom, battery temperature and readable thermal zones every 10 s to
 * `t15.jsonl`. Pass: no MODERATE (or worse) during phase A's first 20 min.
 */
class T15Thermals(ctx: SelfTestActivity) : Screen(ctx, "T15", "Thermals") {
    private val aS get() = ctx.intExtra("t15_s", 1200).takeIf { it > 0 } ?: 1200
    private val bS get() = ctx.intExtra("t15_cam_s", 600).takeIf { it > 0 } ?: 600
    @Volatile private var load = false
    @Volatile private var stage = "A"
    @Volatile private var t0 = 0L
    @Volatile private var tB = 0L
    @Volatile private var last: Map<String, Any?> = emptyMap()
    private var rig: CameraRig? = null
    private var onsetA: Double? = null
    private var onsetB: Double? = null
    private var frame = 0

    override fun intro() = listOf("Phase A: HUD + mic for ${aS / 60} min. Phase B: + camera 720p for ${bS / 60} min.",
        "Logs thermal status every 10 s. Pass: no MODERATE within 20 min of HUD + audio.",
        "Measure the temple with the IR thermometer at the end of each phase; write it on the checklist.")

    override fun status(): List<String> = if (phase == Phase.DONE) listOf("Result: ${result?.status?.wire?.uppercase()}",
        "onset A ${result?.metrics?.get("moderate_onset_s_hud_audio")} s   camera onset ${result?.metrics?.get("camera_onset_s")} s", "TAP = next")
    else listOf("Phase $stage   ${(SystemClock.uptimeMillis() - t0) / 1000} s", "thermal ${last["thermal"]}  headroom ${last["headroom"]}  bat ${last["battery_c"]} °C")

    override fun drawEye(c: Canvas, w: Int, h: Int, eye: Int): Boolean {
        if (phase != Phase.RUNNING) return false
        val u = ctx.ui
        frame++
        // A moving HUD-like load: a sweeping ring and text, redrawn every frame.
        u.stroke.color = u.accent
        val cx = w / 2f + (w / 4f) * kotlin.math.sin(frame / 30.0).toFloat()
        c.drawCircle(cx, h / 2f, minOf(w, h) * 0.2f, u.stroke)
        u.lines(c, 24f * u.scale, 24f * u.scale, w - 48f * u.scale, listOf("${id}  $title") + status(), u.body)
        return true
    }

    override fun start() {
        val r = newResult()
        t0 = SystemClock.uptimeMillis(); stage = "A"; onsetA = null; onsetB = null
        load = true
        r.metrics["thermal_zones"] = r.guard("zones") { zones().keys.toList() }
        save()
        background("mic") {
            val s = ctx.platform.mic.open("VOICE_RECOGNITION", 16000, 1)
            val buf = ShortArray(320); s.start()
            try { while (load) s.read(buf, 0, buf.size) } finally { s.close() }
        }
        background("sampler") {
            while (load && phase == Phase.RUNNING) {
                sample()
                val el = (SystemClock.uptimeMillis() - t0) / 1000
                if (stage == "A" && el >= aS) { stage = "B"; tB = SystemClock.uptimeMillis(); ctx.view.post { startCamera() } }
                if (stage == "B" && SystemClock.uptimeMillis() - tB >= bS * 1000L) { ctx.view.post { complete() }; break }
                Thread.sleep(10_000)
            }
        }
    }

    private fun startCamera() {
        if (phase != Phase.RUNNING) return
        rig = CameraRig(ctx, Size(1280, 720)).also { runCatching { it.start() }.onFailure { e -> result?.error("camera", e) } }
    }

    private fun sample() {
        val p = runCatching { ctx.platform.power.sample() }.getOrNull()
        val z = runCatching { zones() }.getOrDefault(emptyMap())
        val el = (SystemClock.uptimeMillis() - t0) / 1000.0
        val m = mapOf("t_s" to el, "stage" to stage, "thermal" to p?.thermalStatus, "headroom" to p?.thermalHeadroom,
            "battery_c" to p?.temperatureC, "level_pct" to p?.levelPct, "zones_c" to z)
        last = m
        runCatching { File(ctx.runDir, "t15.jsonl").appendText(J.of(m).toString() + "\n") }
        val hot = p?.thermalStatus in HOT
        if (hot && stage == "A" && onsetA == null) onsetA = el
        if (hot && stage == "B" && onsetB == null) onsetB = (SystemClock.uptimeMillis() - tB) / 1000.0
        result?.let { r -> r.metrics["last"] = m; r.metrics["samples"] = (r.metrics["samples"] as? Int ?: 0) + 1; save() }
    }

    /** /sys/class/thermal zones readable without root (type → °C); best effort. */
    private fun zones(): Map<String, Double> = (File("/sys/class/thermal").listFiles() ?: emptyArray())
        .filter { it.name.startsWith("thermal_zone") }
        .mapNotNull { d -> runCatching { File(d, "type").readText().trim() + "#" + d.name.removePrefix("thermal_zone") to File(d, "temp").readText().trim().toDouble() / 1000.0 }.getOrNull() }
        .toMap()

    private fun complete() {
        if (phase != Phase.RUNNING) return
        val r = result ?: return
        load = false; rig?.let { r.metrics["camera"] = it.info(); it.stop() }; rig = null
        r.metrics["hud_audio_s"] = aS; r.metrics["camera_s"] = bS
        r.metrics["moderate_onset_s_hud_audio"] = onsetA
        r.metrics["camera_onset_s"] = onsetB
        r.metrics["camera_onset_note"] = if (onsetB == null) "no MODERATE within $bS s of camera" else "s from camera start to MODERATE+"
        r.metrics["log"] = "t15.jsonl"
        finish(when {
            onsetA != null && onsetA!! < 1200 -> Status.FAIL
            aS < 1200 -> Status.MEASURED
            else -> Status.PASS
        })
    }

    override fun stop() { load = false; rig?.stop(); rig = null }

    companion object { val HOT = setOf("MODERATE", "SEVERE", "CRITICAL", "EMERGENCY", "SHUTDOWN") }
}
