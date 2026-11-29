package edith.selftest.tests

import android.os.SystemClock
import android.util.Size
import edith.selftest.CameraRig
import edith.selftest.Screen
import edith.selftest.SelfTestActivity
import edith.selftest.proto.Fps
import edith.selftest.proto.Status
import java.util.Collections

/**
 * T10 camera: enumerate IDs/sizes/fps ranges, then capture YUV at 640×480 and at 1280×720 for
 * `t10_s` each (default 300 s). Sustained fps = the minimum 10 s window after a 2 s warm-up
 * (TESTS.md "T10 sustained fps"). Pass: 720p sustained ≥10 fps and no session errors.
 */
class T10Camera(ctx: SelfTestActivity) : Screen(ctx, "T10", "Camera") {
    private val perS get() = ctx.intExtra("t10_s", 300).takeIf { it > 0 } ?: 300
    private val sizes = listOf(Size(640, 480), Size(1280, 720))
    @Volatile private var rig: CameraRig? = null
    @Volatile private var k = 0
    @Volatile private var endsAt = 0L
    private val times = Collections.synchronizedList(mutableListOf<Long>())

    override fun intro() = listOf("Enumerates the cameras, then previews 640×480 and 1280×720 for $perS s each.",
        "Pass: ≥10 fps sustained at 720p, no session errors. Keep the glasses on (or pointed at a scene).")

    override fun status(): List<String> {
        if (phase == Phase.DONE) return listOf("Result: ${result?.status?.wire?.uppercase()}",
            "720p sustained ${result?.metrics?.get("sustained_fps_720p")} fps   errors ${result?.metrics?.get("session_errors")}", "TAP = next")
        val rg = rig
        val n = times.size
        return listOf("Size ${sizes.getOrNull(k)?.let { "${it.width}x${it.height}" }} (got ${rg?.size})  fps range ${rg?.fpsRange}",
            "frames $n   overall ${Fps.overall(synchronized(times) { times.toList() })?.let { "%.1f".format(it) } ?: "-"} fps",
            "remaining ${((endsAt - SystemClock.uptimeMillis()) / 1000).coerceAtLeast(0)} s   errors ${rg?.errors?.size ?: 0}")
    }

    override fun start() {
        val r = newResult()
        r.metrics["cameras"] = r.guard("enumerate") { ctx.platform.camera.enumerate() }
        r.metrics["cameras_detail"] = r.guard("describe") { CameraRig.describe(ctx) }
        save()
        k = 0; runSize()
    }

    private fun runSize() {
        if (phase != Phase.RUNNING) return
        times.clear()
        val rg = CameraRig(ctx, sizes[k]) { _, _ -> times += SystemClock.uptimeMillis() }
        rig = rg
        try { rg.start() } catch (t: Throwable) { result?.error("camera.start", t) }
        endsAt = SystemClock.uptimeMillis() + perS * 1000L
        ctx.view.postDelayed({ endSize() }, perS * 1000L)
    }

    private fun endSize() {
        if (phase != Phase.RUNNING) return
        val r = result ?: return
        val rg = rig; rg?.stop(); rig = null
        val t = synchronized(times) { times.toList() }
        val w = Fps.windows(t)
        val key = "${sizes[k].width}x${sizes[k].height}"
        r.metrics[key] = (rg?.info() ?: emptyMap()) + mapOf("seconds" to perS, "fps_overall" to Fps.overall(t),
            "fps_windows" to w, "fps_min_window" to w.minOrNull())
        save()
        k++
        if (k < sizes.size) { runSize(); return }
        @Suppress("UNCHECKED_CAST") val hd = r.metrics["1280x720"] as Map<String, Any?>
        @Suppress("UNCHECKED_CAST") val errs = sizes.sumOf { ((r.metrics["${it.width}x${it.height}"] as Map<String, Any?>)["errors"] as List<*>).size }
        r.metrics["sustained_fps_720p"] = hd["fps_min_window"]
        r.metrics["session_errors"] = errs
        r.metrics["delivered_720p_size"] = hd["size"]
        val sus = hd["fps_min_window"] as Double?
        finish(if (sus != null && sus >= 10.0 && errs == 0 && hd["size"] == "1280x720") Status.PASS else Status.FAIL)
    }

    override fun stop() { rig?.stop(); rig = null }
}
