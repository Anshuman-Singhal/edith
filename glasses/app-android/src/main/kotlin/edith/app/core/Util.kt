package edith.app.core

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import java.nio.ByteBuffer

/** Binary WS frame: `[u32 BE header_len][UTF-8 JSON header][payload]` (interfaces §2). */
object BinFrame {
    fun pack(header: JsonObject, payload: ByteArray): ByteArray {
        val h = header.toString().toByteArray(Charsets.UTF_8)
        return ByteBuffer.allocate(4 + h.size + payload.size).putInt(h.size).put(h).put(payload).array()
    }

    fun unpack(buf: ByteArray): Pair<JsonObject, ByteArray> {
        require(buf.size >= 4) { "short frame" }
        val n = ByteBuffer.wrap(buf, 0, 4).int
        require(n in 0..(buf.size - 4)) { "bad header length $n" }
        val h = Json.parseToJsonElement(String(buf, 4, n, Charsets.UTF_8)).jsonObject
        return h to buf.copyOfRange(4 + n, buf.size)
    }
}

/** Keeps only the newest item: the inset decoder never works through a backlog (hud.md §6). */
class LatestFrameQueue<T : Any> {
    private val lock = Object()
    private var item: T? = null
    var offered = 0L; private set
    var dropped = 0L; private set

    fun offer(x: T) = synchronized(lock) {
        if (item != null) dropped++
        item = x; offered++
        lock.notifyAll()
    }

    fun poll(): T? = synchronized(lock) { item.also { item = null } }

    /** Blocks up to [timeoutMs] for an item. */
    fun take(timeoutMs: Long): T? = synchronized(lock) {
        if (item == null && timeoutMs > 0) lock.wait(timeoutMs)
        item.also { item = null }
    }

    fun clear() = synchronized(lock) { item = null }
}

/** Fixed-size window of samples for p95s (decode ms, frame intervals). */
class Window(private val n: Int = 64) {
    private val xs = ArrayDeque<Double>()
    @Synchronized fun add(x: Double) { xs.addLast(x); while (xs.size > n) xs.removeFirst() }
    @Synchronized fun p95(): Double = edith.platform.Stats.percentile(xs.toList(), 95.0) ?: 0.0
    @Synchronized fun clear() = xs.clear()
}
