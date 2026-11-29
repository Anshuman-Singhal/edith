package edith.selftest.tests

import android.graphics.Canvas
import edith.platform.Gesture
import edith.platform.GestureEvent
import edith.selftest.Screen
import edith.selftest.SelfTestActivity
import edith.selftest.proto.Status
import edith.selftest.proto.T12Client

/**
 * T12 WS soak against `selftest --serve` (the full-app variant with `./edith up` is on the
 * CHECKLIST): 1 Hz pings for `t12_s` (default 1800 s), then a simulated companion kill
 * (`t12_down_s`, default 5 s) and reconnect. The screen shows the link age and STALE after 2 s
 * without a pong, like the HUD; the operator confirms STALE was visible.
 */
class T12Soak(ctx: SelfTestActivity) : Screen(ctx, "T12", "WS soak") {
    private val soakS get() = ctx.intExtra("t12_s", 1800).takeIf { it > 0 } ?: 1800
    private val downS get() = ctx.intExtra("t12_down_s", 5).takeIf { it > 0 } ?: 5
    @Volatile private var client: T12Client? = null
    @Volatile private var asking = false
    @Volatile private var stopFlag = false
    @Volatile private var sawStale = false

    override fun intro() = listOf("Holds a WebSocket to the laptop peer for ${soakS / 60} min (1 Hz pings), then the",
        "peer drops it and refuses for $downS s. Watch for STALE, then answer. Pass: reconnect <3 s.",
        "Peer: " + (ctx.peer?.wsUrl ?: "NONE — provision with --es peer"))

    private fun ageS(): Double? = client?.let { (System.nanoTime() / 1e6 - it.lastPongMs) / 1000.0 }

    override fun status(): List<String> {
        if (phase == Phase.DONE) return listOf("Result: ${result?.status?.wire?.uppercase()}",
            "reconnect ${result?.metrics?.get("reconnect_ms")} ms", "TAP = next")
        if (asking) return listOf("Did the screen show STALE during the outage?", "TAP = yes   2×TAP = no")
        val c = client
        val age = ageS()
        return listOf("phase ${c?.phase ?: "-"}   ${if ((age ?: 0.0) > 2.0) "STALE" else "LINK OK"}  age ${age?.let { "%.1f".format(it) } ?: "-"} s",
            "attempts ${c?.reconnectAttempts ?: 0}")
    }

    override fun drawEye(c: Canvas, w: Int, h: Int, eye: Int): Boolean {
        if (phase != Phase.RUNNING || asking) return false
        val u = ctx.ui
        val age = ageS() ?: 0.0
        val stale = age > 2.0 || client?.connected == false
        if (stale && client?.phase == "outage") sawStale = true
        u.title.textSize = 64f * u.scale
        u.title.color = if (stale) u.bad else u.accent
        c.drawText(if (stale) "STALE %.0f s".format(age) else "LINK OK", 40f * u.scale, h / 2f, u.title)
        u.title.color = u.fg
        u.applyScale(u.scale)
        u.lines(c, 40f * u.scale, h / 2f + 20 * u.scale, w - 80f * u.scale, status().drop(1), u.mono, u.dim)
        return true
    }

    override fun start() {
        val r = newResult()
        val peer = ctx.peer ?: run { r.errors += "no peer provisioned (--es peer ws://<ip>:7400/v1/selftest)"; finish(Status.SKIPPED); return }
        stopFlag = false; sawStale = false
        val c = T12Client(peer, soakS.toDouble(), downS.toDouble()); client = c
        save()
        background("run") {
            r.metrics.putAll(c.run { stopFlag || phase != Phase.RUNNING })
            r.metrics["stale_indicator_drawn"] = sawStale
            save()
            asking = true
        }
    }

    override fun onGesture(e: GestureEvent): Boolean {
        if (phase != Phase.RUNNING) return false
        if (!asking) return e.gesture == Gesture.TAP || e.gesture == Gesture.DOUBLE_TAP
        val yes = when (e.gesture) { Gesture.TAP -> true; Gesture.DOUBLE_TAP -> false; else -> return true }
        val r = result ?: return true
        r.operator["stale_shown"] = yes
        asking = false
        finish(if (r.metrics["pass_reconnect"] == true && yes) Status.PASS else Status.FAIL)
        return true
    }

    override fun stop() { stopFlag = true }
}
