package edith.selftest.tests

import android.content.Context
import android.os.BatteryManager
import android.os.SystemClock
import android.util.Size
import edith.platform.Stats
import edith.selftest.CameraRig
import edith.selftest.Screen
import edith.selftest.SelfTestActivity
import edith.selftest.proto.CurrentNow
import edith.selftest.proto.Fps
import edith.selftest.proto.Status
import edith.selftest.proto.SyntheticModel
import java.util.Collections
import java.util.concurrent.atomic.AtomicBoolean

/**
 * T18 inference harness (TESTS.md "T18 energy"). Steps, `t18_s` seconds each (default 20):
 *  1. idle: sample CURRENT_NOW every 50 ms → units, sign while discharging, update period;
 *  2. camera → frame: 640×480 YUV, arrival − sensor timestamp, luma → 160² preprocessing, and the
 *     synthetic model on the latest frame (end to end);
 *  3. sustained synthetic model with CURRENT_NOW sampling → ms/inference and mJ/inference.
 * The YOLOX-Nano / TFLite step is SKIPPED: no model is fetched yet (D14, P1) and the selftest
 * bundles no TFLite runtime; `bringup.sh --tier all --benchmark-model` runs `benchmark_model` then.
 */
class T18Inference(ctx: SelfTestActivity) : Screen(ctx, "T18", "Inference") {
    private val stepS get() = ctx.intExtra("t18_s", 20).takeIf { it > 0 } ?: 20
    @Volatile private var line = ""
    @Volatile private var stopFlag = false

    override fun intro() = listOf("Unplug the charger. Three ${stepS} s steps: idle CURRENT_NOW; camera → frame → synthetic model;",
        "sustained synthetic model (energy). YOLOX/TFLite: SKIPPED until the model ships (bringup.sh runs benchmark_model).")

    override fun status() = if (phase == Phase.DONE) listOf("Result: ${result?.status?.wire?.uppercase()}",
        "CURRENT_NOW ${(result?.metrics?.get("current_now") as? Map<*, *>)?.let { "${it["units_inferred"]} sign ${it["sign_discharging"]} period ${it["update_period_ms_p50"]} ms" }}",
        "synthetic ${result?.metrics?.get("synthetic_ms_p50")} ms, ${result?.metrics?.get("synthetic_mj_per_inference")} mJ", "TAP = next")
    else listOf(line)

    private fun sampleCurrent(seconds: Int, during: () -> Unit = {}): List<CurrentNow.Sample> {
        val bm = ctx.getSystemService(Context.BATTERY_SERVICE) as BatteryManager
        val out = mutableListOf<CurrentNow.Sample>()
        val end = SystemClock.uptimeMillis() + seconds * 1000L
        var status: String? = null; var volt: Int? = null; var k = 0
        while (SystemClock.uptimeMillis() < end && !stopFlag) {
            if (k++ % 20 == 0) runCatching { ctx.platform.power.sample() }.getOrNull()?.let { status = it.status; volt = it.voltageMv }
            val v = runCatching { bm.getLongProperty(BatteryManager.BATTERY_PROPERTY_CURRENT_NOW) }.getOrNull()?.takeIf { it != Long.MIN_VALUE }
            out += CurrentNow.Sample(SystemClock.uptimeMillis(), v, status, volt)
            during()
            Thread.sleep(50)
        }
        return out
    }

    override fun start() {
        val r = newResult()
        stopFlag = false
        r.metrics["tflite"] = mapOf("status" to "skipped", "reason" to "no YOLOX-Nano model fetched (D14 is P1) and no TFLite runtime in the selftest APK; " +
            "run `tools/bringup.sh --tier all --benchmark-model <benchmark_model> --model <yolox.tflite>` (CPU/GPU/NNAPI) when it ships")
        r.metrics["thermal_before"] = runCatching { ctx.platform.power.sample().thermalStatus }.getOrNull()
        save()
        background("run") {
            // 1. idle CURRENT_NOW semantics
            line = "1/3 idle: sampling CURRENT_NOW every 50 ms for $stepS s — do not touch"
            val idle = sampleCurrent(stepS)
            val cn = CurrentNow.analyze(idle)
            r.metrics["current_now"] = cn; save()
            // 2. camera → frame → model
            line = "2/3 camera 640×480 → frame → synthetic model, $stepS s"
            val model = SyntheticModel(160)
            val camLat = Collections.synchronizedList(mutableListOf<Double>())
            val pre = Collections.synchronizedList(mutableListOf<Double>())
            val inf = Collections.synchronizedList(mutableListOf<Double>())
            val e2e = Collections.synchronizedList(mutableListOf<Double>())
            val arrivals = Collections.synchronizedList(mutableListOf<Long>())
            val busy = AtomicBoolean(false)
            val worker = java.util.concurrent.Executors.newSingleThreadExecutor()
            var tsRealtime = false
            val rig = CameraRig(ctx, Size(640, 480)) { img, arriveNs ->
                arrivals += SystemClock.uptimeMillis()
                if (tsRealtime) camLat += (arriveNs - img.timestamp) / 1e6
                if (!busy.compareAndSet(false, true)) return@CameraRig
                val t0 = System.nanoTime()
                val pl = img.planes[0]; val buf = pl.buffer; val bytes = ByteArray(buf.remaining()); buf.get(bytes)
                val x = model.fromLuma(bytes, img.width, img.height, pl.rowStride)
                val t1 = System.nanoTime(); pre += (t1 - t0) / 1e6
                val sensorNs = img.timestamp
                worker.execute {
                    try {
                        val a = System.nanoTime(); model.run(x); val b = System.nanoTime()
                        inf += (b - a) / 1e6
                        if (tsRealtime) e2e += (SystemClock.elapsedRealtimeNanos() - sensorNs) / 1e6
                    } finally { busy.set(false) }
                }
            }
            try {
                rig.start()
                val t = SystemClock.uptimeMillis()
                while (rig.timestampSource == null && SystemClock.uptimeMillis() - t < 2000) Thread.sleep(20)
                tsRealtime = rig.timestampSource == "realtime"
                val end = SystemClock.uptimeMillis() + stepS * 1000L
                while (SystemClock.uptimeMillis() < end && !stopFlag) Thread.sleep(100)
            } finally { rig.stop(); worker.shutdown(); worker.awaitTermination(2, java.util.concurrent.TimeUnit.SECONDS) }
            fun p(l: List<Double>, q: Double) = Stats.percentile(synchronized(l) { l.toList() }, q)
            r.metrics["camera_to_frame"] = rig.info() + mapOf(
                "comparable" to tsRealtime, "note" to if (tsRealtime) "arrival elapsedRealtimeNanos − Image.timestamp" else "timestamp source UNKNOWN: camera→frame not comparable",
                "camera_to_frame_ms_p50" to p(camLat, 50.0), "camera_to_frame_ms_p95" to p(camLat, 95.0),
                "preprocess_ms_p50" to p(pre, 50.0), "model_ms_p50" to p(inf, 50.0), "model_ms_p95" to p(inf, 95.0),
                "sensor_to_model_done_ms_p50" to p(e2e, 50.0), "sensor_to_model_done_ms_p95" to p(e2e, 95.0),
                "frame_fps" to Fps.overall(synchronized(arrivals) { arrivals.toList() }), "inferences" to inf.size)
            save()
            // 3. sustained synthetic model + energy
            line = "3/3 synthetic model flat out with CURRENT_NOW sampling, $stepS s"
            val times = Collections.synchronizedList(mutableListOf<Double>())
            val running = AtomicBoolean(true)
            val th = Thread({ val inp = model.input(); while (running.get()) { val a = System.nanoTime(); model.run(inp); times += (System.nanoTime() - a) / 1e6 } }, "t18-model")
            th.start()
            val load = try { sampleCurrent(stepS) } finally { running.set(false); th.join(5000) }
            val idleMed = Stats.percentile(idle.mapNotNull { it.value?.toDouble() }, 50.0)
            val loadMed = Stats.percentile(load.mapNotNull { it.value?.toDouble() }, 50.0)
            val ms50 = p(times, 50.0)
            r.metrics["synthetic_model"] = mapOf("name" to "edith-synthetic-conv4", "input" to "3x160x160", "macs" to model.macs,
                "note" to "a CPU reference workload, NOT YOLOX-Nano")
            r.metrics["synthetic_inferences"] = times.size
            r.metrics["synthetic_ms_p50"] = ms50; r.metrics["synthetic_ms_p95"] = p(times, 95.0)
            r.metrics["current_idle_raw_p50"] = idleMed; r.metrics["current_load_raw_p50"] = loadMed
            r.metrics["current_load"] = CurrentNow.analyze(load)
            r.metrics["synthetic_mj_per_inference"] = CurrentNow.energyMj(idleMed, loadMed, cn["voltage_mv_p50"] as Double?, cn["to_ua_scale"] as Int?, ms50)
            r.metrics["thermal_after"] = runCatching { ctx.platform.power.sample().thermalStatus }.getOrNull()
            finish(Status.MEASURED)
        }
    }

    override fun stop() { stopFlag = true }
}
