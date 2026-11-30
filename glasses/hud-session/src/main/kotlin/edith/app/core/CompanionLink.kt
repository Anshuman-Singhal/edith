package edith.app.core

import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit

/** What the session sends through; [CompanionLink] in the app, a recorder in tests. */
interface Transport {
    val connected: Boolean
    fun sendText(s: String): Boolean
    fun sendBinary(b: ByteArray): Boolean
}

/**
 * The glasses' WebSocket to the companion (`ws://<laptop>:7400/v1/ws`, interfaces §3). The first
 * frame of every connection is `sys.hello` with the provisioned token; on loss it reconnects
 * with backoff (0.25, 0.5, 1, 2 s, then every 2 s, each ±25% jitter, never above 2 s; LAN, one
 * client: T12 wants a reconnect <3 s) and calls [Listener.onOpen] again, so the session re-emits
 * `card_shown` / `alert_shown` for whatever is still drawn (C105). The backoff resets only when
 * the companion's first frame arrives (it accepted the hello), and a refusal (4401 bad token,
 * 4403 refused role) stops reconnecting until [restart] or [reprovision], with [refused] saying
 * why (GLS-7). After [shutdown], OkHttp callbacks still in flight are dropped, never thrown on
 * OkHttp's thread (R2-4).
 */
class CompanionLink(
    private val client: OkHttpClient,
    private val url: () -> String,
    private val hello: () -> String,
    private val listener: Listener,
    private val backoffMs: List<Long> = listOf(250, 500, 1000, 2000),
    private val jitter: () -> Double = { kotlin.random.Random.nextDouble() },
) : Transport {
    interface Listener {
        fun onOpen() {}
        fun onText(raw: String) {}
        fun onBinary(b: ByteArray) {}
        fun onClosed(code: Int, reason: String) {}
    }

    private val exec: ScheduledExecutorService = Executors.newSingleThreadScheduledExecutor { r ->
        Thread(r, "edith-link").apply { isDaemon = true }
    }
    @Volatile private var ws: WebSocket? = null
    @Volatile private var running = false
    @Volatile override var connected = false; private set
    @Volatile var connects = 0; private set
    @Volatile var lastClose: String = ""; private set
    /** `4401 bad token` / `4403 …` once the companion refused us; no reconnect until [restart]. */
    @Volatile var refused: String? = null; private set
    private var generation = 0
    private var attempts = 0

    fun start() { if (!running) { running = true; post { connect() } } }

    /** A connected socket is closed cleanly; a connect still in flight is cancelled. */
    fun stop() {
        running = false
        post { generation++; ws?.let { if (connected) it.close(1000, "stop") else it.cancel() }; ws = null; connected = false }
    }

    /** Drop the current socket and connect again now (re-provisioning, watchdog). */
    fun restart() {
        post {
            generation++; ws?.cancel(); ws = null; connected = false; attempts = 0; refused = null
            if (running) connect()
        }
    }

    /** New provisioning: reconnect if ws/token/src [changed], or if the companion refused us, even with the same token (R2-7). */
    fun reprovision(changed: Boolean) { if (changed || refused != null) restart() }

    fun shutdown() { stop(); exec.shutdown() }

    /** Runs [r] on the link thread; dropped once [shutdown] has stopped it (OkHttp callbacks can still arrive). */
    private fun post(r: () -> Unit) { if (!exec.isShutdown) runCatching { exec.execute(r) } }

    override fun sendText(s: String): Boolean = connected && ws?.send(s) == true
    override fun sendBinary(b: ByteArray): Boolean = connected && ws?.send(b.toByteString()) == true

    private fun connect() {
        if (!running) return
        val u = url()
        if (!(u.startsWith("ws://") || u.startsWith("wss://"))) { lastClose = "not provisioned"; retry(generation); return }
        val gen = ++generation
        val req = try { Request.Builder().url(u).build() } catch (e: IllegalArgumentException) {
            lastClose = "bad url"; retry(gen); return
        }
        ws = client.newWebSocket(req, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                post {
                    if (gen != generation) { webSocket.cancel(); return@post }
                    webSocket.send(hello())     // always the first frame (C76)
                    connected = true; connects++
                    listener.onOpen()
                }
            }
            @Volatile private var accepted = false
            override fun onMessage(webSocket: WebSocket, text: String) {
                if (gen != generation) return
                if (!accepted) { accepted = true; post { if (gen == generation) attempts = 0 } }   // hello accepted
                listener.onText(text)
            }
            override fun onMessage(webSocket: WebSocket, bytes: ByteString) { if (gen == generation) listener.onBinary(bytes.toByteArray()) }
            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) { webSocket.close(1000, null) }
            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) { lost(gen, code, reason) }
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                lost(gen, response?.code ?: -1, t.javaClass.simpleName + ": " + (t.message ?: ""))
            }
        })
    }

    private fun lost(gen: Int, code: Int, reason: String) {
        post {
            if (gen != generation) return@post
            connected = false; ws = null; lastClose = "$code $reason"
            if (code == 4401 || code == 4403) refused = lastClose
            listener.onClosed(code, reason)
            if (refused == null) retry(gen)
        }
    }

    private fun retry(gen: Int) {
        if (!running) return
        val d = delayMs(backoffMs, attempts, jitter())
        attempts++
        runCatching { exec.schedule({ if (gen == generation) connect() }, d, TimeUnit.MILLISECONDS) }
    }

    companion object {
        const val MAX_BACKOFF_MS = 2000L

        /** Step [attempt] of [steps] (the last repeats), scaled by 0.75–1.25 for [j] in 0..1, capped at 2 s. */
        fun delayMs(steps: List<Long>, attempt: Int, j: Double): Long =
            minOf(MAX_BACKOFF_MS, (steps[minOf(attempt, steps.size - 1)] * (0.75 + 0.5 * j)).toLong())
    }
}
