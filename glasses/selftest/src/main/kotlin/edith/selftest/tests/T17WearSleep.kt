package edith.selftest.tests

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.os.SystemClock
import edith.platform.Gesture
import edith.platform.GestureEvent
import edith.selftest.Screen
import edith.selftest.SelfTestActivity
import edith.selftest.proto.J
import edith.selftest.proto.Status
import edith.selftest.proto.WsSession
import edith.selftest.proto.PeerConfig
import java.io.File

/**
 * T17 wear/sleep: remove the glasses, put them back on; then idle for `t17_idle_s` (default
 * 600 s). Logs activity lifecycle, screen on/off/user-present broadcasts, any wear/proximity/
 * off-body sensor and (with a peer) link drops and relinks to `t17_events.jsonl`. A marker file
 * notices if the previous T17 run never finished (crash or kill).
 */
class T17WearSleep(ctx: SelfTestActivity) : Screen(ctx, "T17", "Wear/sleep") {
    private val idleS get() = ctx.intExtra("t17_idle_s", 600).takeIf { it > 0 } ?: 600
    private val steps = listOf("remove", "idle", "ask")
    @Volatile private var step = 0
    @Volatile private var idleEnds = 0L
    private val events = java.util.concurrent.ConcurrentLinkedQueue<Map<String, Any?>>()
    private val t0 = SystemClock.elapsedRealtime()
    @Volatile private var linkOn = false
    private val marker get() = File(ctx.filesDir, "t17.marker")
    private val sm by lazy { ctx.getSystemService(Context.SENSOR_SERVICE) as SensorManager }
    private var receiver: BroadcastReceiver? = null
    private val wearSensors = mutableListOf<Sensor>()

    private val sensorListener = object : SensorEventListener {
        override fun onSensorChanged(e: SensorEvent) { log("sensor", mapOf("sensor" to e.sensor.name, "values" to e.values.toList())) }
        override fun onAccuracyChanged(s: Sensor, a: Int) {}
    }

    fun log(kind: String, extra: Map<String, Any?> = emptyMap()) {
        if (phase != Phase.RUNNING) return
        val m = mapOf("t_s" to (SystemClock.elapsedRealtime() - t0) / 1000.0, "uptime_ms" to SystemClock.uptimeMillis(), "kind" to kind, "step" to steps[step]) + extra
        events += m
        runCatching { File(ctx.runDir, "t17_events.jsonl").appendText(J.of(m).toString() + "\n") }
    }

    /** Called by SelfTestActivity for every lifecycle callback. */
    fun onLifecycle(name: String) = log("lifecycle", mapOf("event" to name))

    override fun intro() = listOf("1) Take the glasses OFF, put them down ~30 s, put them back ON, TAP.",
        "2) Put them down idle for ${idleS / 60} min (do not touch); it ends on its own; put them on and TAP.",
        "3) Answer: did it resume cleanly? Everything is logged (lifecycle, screen, sensors, link).") +
        (ctx.previousT17?.let { listOf("NOTE: the previous T17 run ($it) never finished (crash or kill?)") } ?: emptyList())

    override fun status(): List<String> = when {
        phase == Phase.DONE -> listOf("Result: ${result?.status?.wire?.uppercase()}", "${events.size} events logged", "TAP = next")
        steps[step] == "remove" -> listOf("Take the glasses OFF ~30 s, put them back ON, then TAP.", "events ${events.size}")
        steps[step] == "idle" -> listOf("Idle: put them down, do not touch.", "remaining ${((idleEnds - SystemClock.uptimeMillis()) / 1000).coerceAtLeast(0)} s (then put on + TAP)", "events ${events.size}")
        else -> listOf("Did it resume cleanly (no crash, no freeze, display back)?", "TAP = yes   2×TAP = no")
    }

    override fun start() {
        val r = newResult()
        step = 0; events.clear()
        r.metrics["previous_t17_unfinished"] = ctx.previousT17
        runCatching { marker.writeText(ctx.results.runId) }
        val f = IntentFilter().apply { addAction(Intent.ACTION_SCREEN_OFF); addAction(Intent.ACTION_SCREEN_ON); addAction(Intent.ACTION_USER_PRESENT) }
        receiver = object : BroadcastReceiver() { override fun onReceive(c: Context, i: Intent) { log("broadcast", mapOf("action" to i.action)) } }
        r.guard("receiver") {
            if (android.os.Build.VERSION.SDK_INT >= 33) ctx.registerReceiver(receiver, f, Context.RECEIVER_NOT_EXPORTED) else ctx.registerReceiver(receiver, f)
        }
        wearSensors.clear()
        sm.getSensorList(Sensor.TYPE_ALL).filter { s ->
            s.type == Sensor.TYPE_PROXIMITY || s.type == Sensor.TYPE_LOW_LATENCY_OFFBODY_DETECT ||
                listOf("wear", "prox", "hall", "body", "psensor").any { s.name.lowercase().contains(it) || s.stringType.lowercase().contains(it) }
        }.forEach { s -> if (sm.registerListener(sensorListener, s, SensorManager.SENSOR_DELAY_NORMAL)) wearSensors += s }
        r.metrics["wear_sensors"] = wearSensors.map { "${it.name} (${it.stringType})" }
        log("start")
        ctx.peer?.let { startLink(it) }
        save()
    }

    private fun startLink(peer: PeerConfig) {
        linkOn = true
        background("link") {
            var ws: WsSession? = null; var seq = 0; var up = false; var downAt = 0L
            while (linkOn && phase == Phase.RUNNING) {
                try {
                    if (ws == null || ws.closed) { ws = WsSession(PeerConfig.client(), peer.wsFor("t12")).awaitOpen(2000); ws.await("hello", 2000) }
                    ws.send(J.obj("type" to "t12.ping", "seq" to ++seq))
                    val ok = ws.await("t12.pong", 2000) != null
                    if (ok && !up) { log("link_up", if (downAt > 0) mapOf("down_ms" to SystemClock.uptimeMillis() - downAt) else emptyMap()); up = true }
                    if (!ok) throw java.io.IOException("no pong")
                } catch (t: Throwable) {
                    if (up) { log("link_down", mapOf("why" to t.message)); downAt = SystemClock.uptimeMillis() }
                    up = false; runCatching { ws?.close() }; ws = null
                }
                Thread.sleep(1000)
            }
            runCatching { ws?.close() }
        }
    }

    override fun onGesture(e: GestureEvent): Boolean {
        if (phase != Phase.RUNNING) return false
        val r = result ?: return true
        when (steps[step]) {
            "remove" -> if (e.gesture == Gesture.TAP) { log("tap_remove_done"); step = 1; idleEnds = SystemClock.uptimeMillis() + idleS * 1000L; log("idle_start") }
            "idle" -> if (e.gesture == Gesture.TAP && SystemClock.uptimeMillis() >= idleEnds) { log("tap_idle_done"); step = 2 }
            "ask" -> {
                val yes = when (e.gesture) { Gesture.TAP -> true; Gesture.DOUBLE_TAP -> false; else -> return true }
                r.operator["clean_resume"] = yes
                complete(yes)
            }
        }
        save(); return true
    }

    private fun complete(clean: Boolean) {
        val r = result ?: return
        log("end")
        val ev = events.toList()
        r.metrics["events"] = ev.size
        r.metrics["lifecycle_counts"] = ev.filter { it["kind"] == "lifecycle" }.groupingBy { it["event"].toString() }.eachCount()
        r.metrics["screen_offs"] = ev.count { it["action"] == Intent.ACTION_SCREEN_OFF }
        r.metrics["link_drops"] = ev.count { it["kind"] == "link_down" }
        r.metrics["link_relink_ms"] = ev.filter { it["kind"] == "link_up" }.mapNotNull { it["down_ms"] }
        r.metrics["idle_s"] = idleS
        r.metrics["log"] = "t17_events.jsonl"
        stop()
        runCatching { marker.delete() }
        finish(if (clean) Status.MEASURED else Status.FAIL)
    }

    override fun stop() {
        linkOn = false
        runCatching { receiver?.let { ctx.unregisterReceiver(it) } }; receiver = null
        runCatching { sm.unregisterListener(sensorListener) }
    }
}
