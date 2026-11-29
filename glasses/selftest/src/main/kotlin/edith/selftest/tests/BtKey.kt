package edith.selftest.tests

import android.os.SystemClock
import edith.platform.GestureEvent
import edith.platform.PcmStream
import edith.platform.RawKey
import edith.platform.Stats
import edith.selftest.Screen
import edith.selftest.SelfTestActivity
import edith.selftest.proto.J
import edith.selftest.proto.Status
import java.io.File
import java.util.concurrent.Executors

/**
 * BT HID PTT key (TESTS.md §Additions BT; C46, C72): pair the button in Settings first. Hold it
 * ~1 s, 5 times. Every KeyEvent goes to `bt_raw.jsonl` (B1). For each first DOWN (repeat 0):
 * DOWN → first captured audio frame on a pre-constructed recorder, as in T7. Key-sourced
 * gestures are swallowed here, so advance with a temple TAP.
 */
class BtKey(ctx: SelfTestActivity) : Screen(ctx, "BT", "BT HID PTT key") {
    private val want = 5
    private var mic: PcmStream? = null
    private val audio = Executors.newSingleThreadExecutor()
    private var rawLog: java.io.Writer? = null
    private val presses = mutableListOf<MutableMap<String, Any?>>()
    private var cur: MutableMap<String, Any?>? = null
    private val lat = mutableListOf<Double>()
    private val keys = sortedSetOf<String>()

    override fun intro() = listOf("Pair the BT HID button in Settings → Bluetooth first.",
        "Hold the BT button ~1 s, release; 5 times. Pass: 5/5 DOWN+UP, DOWN → first audio frame ≤100 ms.",
        "A temple TAP ends the test.")

    override fun status() = if (phase == Phase.DONE) listOf("Result: ${result?.status?.wire?.uppercase()}",
        "keys $keys  presses ${presses.count { it["hold_ms"] != null }}/$want  p95 ${result?.metrics?.get("down_to_first_frame_ms_p95")} ms", "TAP = next")
    else listOf("presses ${presses.count { it["hold_ms"] != null }} / $want", "keys seen: ${keys.joinToString()}",
        "last DOWN → audio ${lat.lastOrNull()?.let { "%.1f".format(it) } ?: "-"} ms", "", "Temple TAP = done")

    override fun start() {
        val r = newResult()
        presses.clear(); lat.clear(); keys.clear()
        rawLog = File(ctx.runDir, "bt_raw.jsonl").bufferedWriter()
        audio.execute { try { mic = ctx.platform.mic.open("VOICE_RECOGNITION", 16000, 1) } catch (t: Throwable) { r.error("mic.open", t) } }
        r.metrics["raw_log"] = "bt_raw.jsonl"
        save()
    }

    override fun onKey(e: RawKey) {
        if (phase != Phase.RUNNING) return
        runCatching { rawLog?.write(J.of(mapOf("t" to e.tMonoMs, "et" to e.eventTimeMs, "a" to e.action, "code" to e.keyCode, "key" to e.keyName,
            "rep" to e.repeatCount, "dev" to e.deviceId, "dev_name" to e.deviceName)).toString() + "\n"); rawLog?.flush() }
        keys += "${e.keyName}@${e.deviceName}"
        when {
            e.action == "DOWN" && e.repeatCount == 0 -> {
                val m = linkedMapOf<String, Any?>("key" to e.keyName, "code" to e.keyCode, "device" to e.deviceName, "repeats" to 0)
                cur = m
                val downEt = e.eventTimeMs
                audio.execute {
                    val s = mic ?: run { m["audio_error"] = "mic unavailable"; return@execute }
                    try {
                        val buf = ShortArray(320); s.start(); var n = 0
                        while (n == 0) n = s.read(buf, 0, buf.size)
                        val l = (SystemClock.uptimeMillis() - downEt).toDouble()
                        if (n < 0) m["audio_error"] = "read=$n" else { m["down_to_first_frame_ms"] = l; synchronized(lat) { lat += l } }
                    } catch (t: Throwable) { m["audio_error"] = "${t.javaClass.simpleName}: ${t.message}" }
                }
            }
            e.action == "DOWN" -> cur?.let { it["repeats"] = e.repeatCount }
            e.action == "UP" -> cur?.let { m ->
                m["hold_ms"] = e.eventTimeMs - (m["down_et"] as Long? ?: e.eventTimeMs)
                presses += m; cur = null
                audio.execute { runCatching { (mic as? edith.platform.generic.AudioRecordStream)?.record?.stop() } }
                update()
            }
        }
        if (e.action == "DOWN" && e.repeatCount == 0) cur?.set("down_et", e.eventTimeMs)
    }

    override fun onGesture(e: GestureEvent): Boolean {
        if (phase != Phase.RUNNING) return false
        if (!isTemple(e)) return true // the BT key may map to ENTER/DPAD: swallow it here
        if (e.gesture == edith.platform.Gesture.TAP) complete()
        return true
    }

    private fun update() {
        val r = result ?: return
        val l = synchronized(lat) { lat.toList() }
        r.metrics["presses"] = presses.map { it.toMap() }
        r.metrics["keys_seen"] = keys.toList()
        r.metrics["down_to_first_frame_ms_p50"] = Stats.percentile(l, 50.0)
        r.metrics["down_to_first_frame_ms_p95"] = Stats.percentile(l, 95.0)
        save()
    }

    private fun complete() {
        update()
        val r = result ?: return
        stop()
        val full = presses.count { it["hold_ms"] != null }
        val p95 = r.metrics["down_to_first_frame_ms_p95"] as Double?
        r.metrics["down_up_presses"] = full
        finish(when {
            presses.isEmpty() -> Status.FAIL
            full >= want && p95 != null && p95 <= 100.0 -> Status.PASS
            else -> Status.FAIL
        })
    }

    override fun stop() { runCatching { rawLog?.close() }; rawLog = null; audio.execute { runCatching { mic?.close() }; mic = null } }
}
