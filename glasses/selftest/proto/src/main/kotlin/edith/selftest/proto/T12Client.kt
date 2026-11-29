package edith.selftest.proto

import edith.platform.Stats
import okhttp3.OkHttpClient

/**
 * T12 WS soak (SDK-free): 1 Hz pings to `selftest --serve` for [soakS], then `t12.drop` (the
 * peer closes the link and refuses it for [downS], a simulated companion kill), then reconnect
 * attempts every 250 ms. The reconnect time is measured by the peer (TESTS.md "T12 reconnect").
 * [lastPongMs] (monotonic ms) drives the staleness indicator on the glasses.
 */
class T12Client(
    private val peer: PeerConfig,
    private val soakS: Double,
    private val downS: Double = 5.0,
    private val http: OkHttpClient = PeerConfig.client(),
    private val retryMs: Long = 250,
) {
    @Volatile var lastPongMs: Double = nowMs(); private set
    @Volatile var phase: String = "connecting"; private set
    @Volatile var connected = false; private set

    private fun connect(): WsSession {
        val ws = WsSession(http, peer.wsFor("t12")).awaitOpen(3000)
        ws.await("hello", 3000) ?: run { ws.close(); throw java.io.IOException("no hello") }
        connected = true
        return ws
    }

    private fun ping(ws: WsSession, seq: Int, rtts: MutableList<Double>): Boolean {
        val t0 = nowMs()
        if (!ws.send(J.obj("type" to "t12.ping", "seq" to seq))) return false
        return try {
            if (ws.await("t12.pong", 2000) != null) { rtts += nowMs() - t0; lastPongMs = nowMs(); true } else false
        } catch (_: java.io.IOException) { false }
    }

    fun run(stop: () -> Boolean = { false }): Map<String, Any?> {
        val r = linkedMapOf<String, Any?>("peer" to peer.wsUrl, "soak_s" to soakS, "down_s" to downS, "retry_ms" to retryMs)
        val errors = mutableListOf<String>()
        val rtts = mutableListOf<Double>()
        var ws: WsSession? = null
        var pings = 0; var missed = 0; var unexpected = 0
        try {
            ws = connect()
            phase = "soak"
            val t0 = nowMs()
            while (nowMs() - t0 < soakS * 1000 && !stop()) {
                val tick = nowMs()
                pings++
                if (!ping(ws!!, pings, rtts)) {
                    missed++
                    if (ws.closed || ws.failure != null) {
                        unexpected++; connected = false; runCatching { ws.close() }
                        ws = retryConnect(30_000, errors) ?: break
                    }
                }
                val left = 1000 - (nowMs() - tick)
                if (left > 0) Thread.sleep(left.toLong())
            }
            r["soak_actual_s"] = (nowMs() - t0) / 1000.0
            r["pings"] = pings; r["missed"] = missed; r["unexpected_disconnects"] = unexpected
            r["rtt_ms_p50"] = Stats.percentile(rtts, 50.0); r["rtt_ms_p95"] = Stats.percentile(rtts, 95.0); r["rtt_ms_max"] = rtts.maxOrNull()
            // Simulated companion kill.
            phase = "outage"
            val tDrop = nowMs()
            ws?.send(J.obj("type" to "t12.drop", "down_s" to downS, "soak_s" to soakS, "pings" to pings))
            val dead = nowMs() + 3000
            while (ws != null && !ws.closed && nowMs() < dead) Thread.sleep(20)
            runCatching { ws?.close() }; connected = false
            val again = retryConnect(((downS + 30) * 1000).toLong(), errors)
            ws = again
            if (again != null) {
                r["outage_ms_client"] = nowMs() - tDrop
                val rec = runCatching { again.await("t12.reconnected", 3000) }.getOrNull()
                r["reconnect_ms"] = rec?.let { J.num(it, "reconnect_ms") }
                r["refused_ms"] = rec?.let { J.num(it, "refused_ms") }
                phase = "verify"
                val post = mutableListOf<Double>()
                r["post_pings_ok"] = (1..3).count { ping(again, 100_000 + it, post) }
                again.send(J.obj("type" to "t12.result", "soak_s" to soakS, "pings" to pings, "missed" to missed,
                    "reconnect_ms" to r["reconnect_ms"], "outage_ms_client" to r["outage_ms_client"]))
            }
        } catch (t: Throwable) {
            errors += "${t.javaClass.simpleName}: ${t.message}"
        } finally {
            runCatching { ws?.close() }
            phase = "done"
        }
        val rec = r["reconnect_ms"] as? Double
        r["errors"] = errors
        r["pass_reconnect"] = rec != null && rec < 3000 && (r["post_pings_ok"] as? Int ?: 0) >= 1
        return r
    }

    private fun retryConnect(budgetMs: Long, errors: MutableList<String>): WsSession? {
        val end = nowMs() + budgetMs
        var attempts = 0
        var last: String? = null
        while (nowMs() < end) {
            attempts++
            try { val w = connect(); reconnectAttempts += attempts; return w }
            catch (t: Throwable) { last = t.message }
            Thread.sleep(retryMs)
        }
        reconnectAttempts += attempts
        errors += "reconnect failed after $attempts attempts: $last"
        return null
    }

    @Volatile var reconnectAttempts = 0; private set
}
