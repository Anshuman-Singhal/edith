package edith.selftest.proto

import edith.platform.Stats
import kotlin.math.abs

/** T8 heading math (TESTS.md "T8 heading" definition). Degrees throughout. */
object Heading {
    fun wrap360(d: Double): Double = ((d % 360.0) + 360.0) % 360.0
    fun wrap180(d: Double): Double { val w = wrap360(d); return if (w > 180.0) w - 360.0 else w }
    fun error(measured: Double, truth: Double): Double = wrap180(measured - truth)

    /** Largest |wrap180(h - h0)| over a still window; null if empty. */
    fun drift(samples: List<Double>): Double? {
        if (samples.isEmpty()) return null
        val h0 = samples.first()
        return samples.maxOf { abs(wrap180(it - h0)) }
    }

    fun circularMean(samples: List<Double>): Double? {
        if (samples.isEmpty()) return null
        val s = samples.sumOf { kotlin.math.sin(Math.toRadians(it)) }
        val c = samples.sumOf { kotlin.math.cos(Math.toRadians(it)) }
        return wrap360(Math.toDegrees(kotlin.math.atan2(s, c)))
    }

    /** N/E/S/W cardinal truths in order. */
    val CARDINALS = listOf("N" to 0.0, "E" to 90.0, "S" to 180.0, "W" to 270.0)
}

/** T10 / T18 frame-rate windows (TESTS.md "T10 sustained fps"). */
object Fps {
    /** Frames per second in consecutive full windows, starting [skipMs] after the first frame. */
    fun windows(tMs: List<Long>, windowMs: Long = 10_000, skipMs: Long = 2_000): List<Double> {
        if (tMs.size < 2) return emptyList()
        val s = tMs.sorted()
        val start = s.first() + skipMs
        val out = mutableListOf<Double>()
        var w0 = start
        while (w0 + windowMs <= s.last()) {
            val n = s.count { it >= w0 && it < w0 + windowMs }
            out += n * 1000.0 / windowMs
            w0 += windowMs
        }
        return out
    }

    fun overall(tMs: List<Long>): Double? {
        if (tMs.size < 2) return null
        val span = (tMs.max() - tMs.min()).toDouble()
        return if (span <= 0) null else (tMs.size - 1) * 1000.0 / span
    }
}

/**
 * T18 / T14 `CURRENT_NOW` semantics (TESTS.md "T18 energy"): units, sign while discharging,
 * and update period, from fast samples of BatteryManager.BATTERY_PROPERTY_CURRENT_NOW.
 */
object CurrentNow {
    data class Sample(val tMs: Long, val value: Long?, val status: String?, val voltageMv: Int?)

    fun analyze(samples: List<Sample>): Map<String, Any?> {
        val vals = samples.filter { it.value != null }
        val readable = vals.any { it.value != 0L }
        val changes = mutableListOf<Long>()
        var prev: Sample? = null
        for (s in vals) { if (prev != null && s.value != prev.value) changes += s.tMs; if (prev == null || s.value != prev.value) prev = s }
        val periods = changes.zipWithNext { a, b -> (b - a).toDouble() }
        val mags = vals.mapNotNull { it.value?.let { v -> abs(v).toDouble() } }.filter { it > 0 }
        val medMag = Stats.percentile(mags, 50.0)
        // 0.1–5 W at 3.5–4.4 V is 25–1400 mA: µA reads ≥20 000, mA reads ≤ a few thousand.
        val units = when { medMag == null -> null; medMag >= 20_000 -> "uA"; else -> "mA" }
        fun signWhile(status: String): String? {
            val v = vals.filter { it.status == status }.mapNotNull { it.value?.toDouble() }.filter { it != 0.0 }
            val m = Stats.percentile(v, 50.0) ?: return null
            return if (m < 0) "negative" else "positive"
        }
        return linkedMapOf(
            "samples" to samples.size, "readable" to readable,
            "units_inferred" to units, "to_ua_scale" to when (units) { "uA" -> 1; "mA" -> 1000; else -> null },
            "median_abs_raw" to medMag,
            "sign_discharging" to signWhile("discharging"), "sign_charging" to signWhile("charging"),
            "value_changes" to changes.size,
            "update_period_ms_p50" to Stats.percentile(periods, 50.0),
            "update_period_ms_min" to periods.minOrNull(),
            "voltage_mv_p50" to Stats.percentile(samples.mapNotNull { it.voltageMv?.toDouble() }, 50.0),
        )
    }

    /** mJ per inference = V × (|I_load| − |I_idle|) × t; currents raw, scaled to µA by [toUa]. */
    fun energyMj(idleRaw: Double?, loadRaw: Double?, voltageMv: Double?, toUa: Int?, msPerInference: Double?): Double? {
        if (idleRaw == null || loadRaw == null || voltageMv == null || toUa == null || msPerInference == null) return null
        val dA = (abs(loadRaw) - abs(idleRaw)) * toUa / 1e6
        return dA * (voltageMv / 1000.0) * msPerInference
    }
}

/**
 * T18 synthetic CPU reference workload: four 3×3 conv + ReLU layers on a 3×[size]×[size] input
 * with fixed pseudo-random weights (~8.8 M MAC at 160). It is NOT YOLOX-Nano; it exercises the
 * timing and energy harness until the real model and a TFLite runtime ship (D14, P1).
 */
class SyntheticModel(val size: Int = 160, seed: Long = 7) {
    private data class Layer(val cin: Int, val cout: Int, val stride: Int, val w: FloatArray)
    private val layers: List<Layer>
    val macs: Long

    init {
        var x = seed
        fun rnd(): Float { x = x * 6364136223846793005L + 1442695040888963407L; return ((x ushr 40).toInt() and 0xFFFF) / 65536f - 0.5f }
        val spec = listOf(Triple(3, 8, 2), Triple(8, 16, 2), Triple(16, 32, 2), Triple(32, 32, 1))
        layers = spec.map { (ci, co, st) -> Layer(ci, co, st, FloatArray(co * ci * 9) { rnd() * 0.3f }) }
        var hw = size; var m = 0L
        for (l in layers) { hw /= l.stride; m += hw.toLong() * hw * l.cout * l.cin * 9 }
        macs = m
    }

    /** Fills a deterministic input (or from a luma plane via [fromLuma]). */
    fun input(): FloatArray = FloatArray(3 * size * size) { ((it * 2654435761L) % 255).toFloat() / 255f }

    /** Downsamples a luma plane (row stride [rowStride]) to 3×size×size in 0..1. */
    fun fromLuma(y: ByteArray, w: Int, h: Int, rowStride: Int): FloatArray {
        val out = FloatArray(3 * size * size)
        for (j in 0 until size) for (i in 0 until size) {
            val v = (y[(j * h / size) * rowStride + (i * w / size)].toInt() and 0xFF) / 255f
            val k = j * size + i
            out[k] = v; out[size * size + k] = v; out[2 * size * size + k] = v
        }
        return out
    }

    /** Runs the network; returns the mean of the last activation (a checksum). */
    fun run(input: FloatArray): Float {
        var a = input; var hw = size
        for (l in layers) {
            val ohw = hw / l.stride
            val o = FloatArray(l.cout * ohw * ohw)
            for (co in 0 until l.cout) for (oy in 0 until ohw) for (ox in 0 until ohw) {
                var acc = 0f
                for (ci in 0 until l.cin) {
                    val wb = (co * l.cin + ci) * 9; val ab = ci * hw * hw
                    for (ky in 0 until 3) {
                        val iy = oy * l.stride + ky - 1
                        if (iy < 0 || iy >= hw) continue
                        for (kx in 0 until 3) {
                            val ix = ox * l.stride + kx - 1
                            if (ix < 0 || ix >= hw) continue
                            acc += a[ab + iy * hw + ix] * l.w[wb + ky * 3 + kx]
                        }
                    }
                }
                o[(co * ohw + oy) * ohw + ox] = if (acc > 0f) acc else 0f
            }
            a = o; hw = ohw
        }
        return a.average().toFloat()
    }
}
