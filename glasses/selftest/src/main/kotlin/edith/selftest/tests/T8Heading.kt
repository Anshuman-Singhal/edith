package edith.selftest.tests

import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.os.SystemClock
import edith.platform.Gesture
import edith.platform.GestureEvent
import edith.selftest.Screen
import edith.selftest.SelfTestActivity
import edith.selftest.proto.Heading
import edith.selftest.proto.Status
import java.util.concurrent.ConcurrentLinkedDeque

/**
 * T8 heading (TESTS.md "T8 heading"): list sensors, figure-8 calibration, N/E/S/W against a
 * phone compass (TAP at each), then a still window. Both the remapped ("forward", display facing
 * the eye) and the raw azimuth are recorded, because the glasses' axes are UNVERIFIED.
 */
class T8Heading(ctx: SelfTestActivity) : Screen(ctx, "T8", "Heading") {
    private val stillS get() = ctx.intExtra("t8_still_s", 300).takeIf { it > 0 } ?: 300
    private val steps by lazy { listOf("calibrate") + Heading.CARDINALS.map { it.first } + listOf("still") }
    @Volatile private var step = 0
    @Volatile private var fwd: Double? = null
    @Volatile private var raw: Double? = null
    @Volatile private var accuracy: Int? = null
    private var sensorName: String? = null
    private val recent = ConcurrentLinkedDeque<Triple<Long, Double, Double>>() // t, fwd, raw
    private val still = mutableListOf<Double>()
    private val stillRaw = mutableListOf<Double>()
    private var stillEnds = 0L
    private val sm by lazy { ctx.getSystemService(Context.SENSOR_SERVICE) as SensorManager }
    private val rot = FloatArray(9); private val remap = FloatArray(9); private val o = FloatArray(3)
    private val grav = FloatArray(3); private val mag = FloatArray(3); private var haveG = false; private var haveM = false

    private val listener = object : SensorEventListener {
        override fun onSensorChanged(e: SensorEvent) {
            when (e.sensor.type) {
                Sensor.TYPE_ROTATION_VECTOR, Sensor.TYPE_GEOMAGNETIC_ROTATION_VECTOR -> SensorManager.getRotationMatrixFromVector(rot, e.values)
                Sensor.TYPE_ACCELEROMETER -> { e.values.copyInto(grav, 0, 0, 3); haveG = true; return }
                Sensor.TYPE_MAGNETIC_FIELD -> { e.values.copyInto(mag, 0, 0, 3); haveM = true; if (!haveG || !SensorManager.getRotationMatrix(rot, null, grav, mag)) return }
                else -> return
            }
            SensorManager.getOrientation(rot, o); val r = Heading.wrap360(Math.toDegrees(o[0].toDouble()))
            SensorManager.remapCoordinateSystem(rot, SensorManager.AXIS_X, SensorManager.AXIS_Z, remap)
            SensorManager.getOrientation(remap, o); val f = Heading.wrap360(Math.toDegrees(o[0].toDouble()))
            fwd = f; raw = r
            val now = SystemClock.uptimeMillis()
            recent.addLast(Triple(now, f, r)); while ((recent.peekFirst()?.first ?: now) < now - 1500) recent.pollFirst()
        }
        override fun onAccuracyChanged(s: Sensor, a: Int) { if (s.type != Sensor.TYPE_ACCELEROMETER) accuracy = a }
    }

    override fun intro() = listOf(
        "Lists the sensors, then: figure-8 calibration; face N, E, S, W by a phone compass",
        "(hold still, TAP at each); then hold still ${stillS / 60} min. Pass: error ≤15°, drift ≤5°.",
    )

    override fun status(): List<String> {
        if (phase == Phase.DONE) return listOf("Result: ${result?.status?.wire?.uppercase()}",
            "errors ${result?.metrics?.get("errors_deg")}", "drift ${result?.metrics?.get("drift_deg")}°", "TAP = next")
        val h = "heading ${fwd?.let { "%.0f°".format(it) } ?: "-"} (raw ${raw?.let { "%.0f°".format(it) } ?: "-"})  acc $accuracy  [$sensorName]"
        return when (val s = steps[step]) {
            "calibrate" -> listOf("Move your head in a figure-8 for ~10 s.", "TAP when done.", "", h)
            "still" -> listOf("Hold STILL (put the glasses down facing one way).", "remaining ${((stillEnds - SystemClock.uptimeMillis()) / 1000).coerceAtLeast(0)} s", "", h)
            else -> listOf("Face $s by the phone compass. Hold still, then TAP.", "", h)
        }
    }

    override fun start() {
        val r = newResult()
        step = 0; still.clear(); stillRaw.clear()
        r.metrics["sensors"] = r.guard("sensors") { ctx.platform.pose.sensors() }
        val pick = listOf(Sensor.TYPE_ROTATION_VECTOR, Sensor.TYPE_GEOMAGNETIC_ROTATION_VECTOR).firstNotNullOfOrNull { sm.getDefaultSensor(it) }
        if (pick != null) { sensorName = pick.name; sm.registerListener(listener, pick, SensorManager.SENSOR_DELAY_GAME) }
        else {
            val a = sm.getDefaultSensor(Sensor.TYPE_ACCELEROMETER); val m = sm.getDefaultSensor(Sensor.TYPE_MAGNETIC_FIELD)
            if (a != null && m != null) { sensorName = "accel+mag"; sm.registerListener(listener, a, SensorManager.SENSOR_DELAY_GAME); sm.registerListener(listener, m, SensorManager.SENSOR_DELAY_GAME) }
            else { r.errors += "no rotation vector or magnetometer"; finish(Status.FAIL); return }
        }
        r.metrics["heading_sensor"] = sensorName
        r.metrics["definition"] = "forward = azimuth after remapCoordinateSystem(AXIS_X, AXIS_Z); raw = unremapped azimuth"
        save()
    }

    override fun onGesture(e: GestureEvent): Boolean {
        if (phase != Phase.RUNNING) return false
        if (e.gesture != Gesture.TAP) return e.gesture == Gesture.DOUBLE_TAP
        val r = result ?: return true
        when (val s = steps[step]) {
            "calibrate" -> { r.metrics["accuracy_after_calibration"] = accuracy; step++ }
            "still" -> {}
            else -> {
                val win = recent.toList()
                val f = Heading.circularMean(win.map { it.second }); val rw = Heading.circularMean(win.map { it.third })
                val truth = Heading.CARDINALS.first { it.first == s }.second
                @Suppress("UNCHECKED_CAST") val m = (r.metrics.getOrPut("cardinals") { linkedMapOf<String, Any?>() } as MutableMap<String, Any?>)
                m[s] = mapOf("truth" to truth, "forward" to f, "raw" to rw, "err_forward" to f?.let { Heading.error(it, truth) },
                    "err_raw" to rw?.let { Heading.error(it, truth) }, "accuracy" to accuracy)
                step++
                if (steps[step] == "still") { stillEnds = SystemClock.uptimeMillis() + stillS * 1000L; stillTick() }
            }
        }
        save(); return true
    }

    private fun stillTick() {
        if (phase != Phase.RUNNING) return
        fwd?.let { still += it }; raw?.let { stillRaw += it }
        if (SystemClock.uptimeMillis() >= stillEnds) { complete(); return }
        ctx.view.postDelayed({ stillTick() }, 1000)
    }

    private fun complete() {
        val r = result ?: return
        runCatching { sm.unregisterListener(listener) }
        @Suppress("UNCHECKED_CAST") val c = (r.metrics["cardinals"] as? Map<String, Map<String, Any?>>) ?: emptyMap()
        val errs = c.mapValues { it.value["err_forward"] as Double? }
        r.metrics["errors_deg"] = errs
        r.metrics["errors_raw_deg"] = c.mapValues { it.value["err_raw"] as Double? }
        r.metrics["max_abs_error_deg"] = errs.values.filterNotNull().maxOfOrNull { kotlin.math.abs(it) }
        r.metrics["drift_deg"] = Heading.drift(still); r.metrics["drift_raw_deg"] = Heading.drift(stillRaw)
        r.metrics["still_s"] = stillS; r.metrics["still_samples"] = still.size
        val maxErr = r.metrics["max_abs_error_deg"] as Double?; val drift = r.metrics["drift_deg"] as Double?
        finish(if (errs.size == 4 && errs.values.all { it != null } && maxErr != null && maxErr <= 15 && drift != null && drift <= 5) Status.PASS else Status.FAIL)
    }

    override fun stop() { runCatching { sm.unregisterListener(listener) } }
}
