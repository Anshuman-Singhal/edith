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
 * with backoff (0.5, 1, 2, 4 s, then every 4 s) and calls [Listener.onOpen] again, so the
 * session re-emits `card_shown` / `alert_shown` for whatever is still drawn (C105).
 */
class CompanionLink(
    private val client: OkHttpClient,
    private val url: () -> String,
    private val hello: () -> String,
    private val listener: Listener,
    private val backoffMs: List<Long> = listOf(500, 1000, 2000, 4000),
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
    private var generation = 0
    private var attempts = 0

    fun start() { if (!running) { running = true; exec.execute { connect() } } }

    fun stop() {
        running = false
        exec.execute { generation++; ws?.close(1000, "stop"); ws = null; connected = false }
    }

    /** Drop the current socket and connect again now (re-provisioning, watchdog). */
    fun restart() {
        exec.execute {
            generation++; ws?.cancel(); ws = null; connected = false; attempts = 0
            if (running) connect()
        }
    }

    fun shutdown() { stop(); exec.shutdown() }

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
                exec.execute {
                    if (gen != generation) { webSocket.cancel(); return@execute }
                    webSocket.send(hello())     // always the first frame (C76)
                    connected = true; attempts = 0; connects++
                    listener.onOpen()
                }
            }
            override fun onMessage(webSocket: WebSocket, text: String) { if (gen == generation) listener.onText(text) }
            override fun onMessage(webSocket: WebSocket, bytes: ByteString) { if (gen == generation) listener.onBinary(bytes.toByteArray()) }
            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) { webSocket.close(1000, null) }
            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) { lost(gen, code, reason) }
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                lost(gen, response?.code ?: -1, t.javaClass.simpleName + ": " + (t.message ?: ""))
            }
        })
    }

    private fun lost(gen: Int, code: Int, reason: String) {
        exec.execute {
            if (gen != generation) return@execute
            connected = false; ws = null; lastClose = "$code $reason"
            listener.onClosed(code, reason)
            retry(gen)
        }
    }

    private fun retry(gen: Int) {
        if (!running) return
        val d = backoffMs[minOf(attempts, backoffMs.size - 1)]
        attempts++
        exec.schedule({ if (gen == generation) connect() }, d, TimeUnit.MILLISECONDS)
    }
}
