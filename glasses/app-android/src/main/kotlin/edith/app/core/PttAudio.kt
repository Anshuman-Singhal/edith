package edith.app.core

import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/** One 20 ms PCM16 mono frame; [tStartMs] is the capture start on the glasses' uptime clock. */
class PcmFrame(val pcm: ByteArray, val tStartMs: Long)

/**
 * The PTT audio path (C46; interfaces §2–§3): the mic opens on single-pointer DOWN into a ring of
 * the last [ringMs] (500 ms); on `ptt_down` the ring is flushed first as `audio.up` frames with
 * `preroll: true`, then live frames follow with `preroll: false`. An early UP, a slide or a second
 * pointer [release]s it and nothing is uploaded. Thread-safe: frames arrive on the mic thread.
 */
class PttAudioPipe(
    private val send: (header: JsonObject, payload: ByteArray) -> Unit,
    private val wallMs: () -> Long,
    var ringMs: Int = 500,
    val sampleRate: Int = 16_000,
    val frameMs: Int = 20,
) {
    enum class State { OFF, ARMED, STREAMING }

    @Volatile var state = State.OFF; private set
    private val ring = ArrayDeque<PcmFrame>()
    private var fromMs = Long.MIN_VALUE
    private var seq = 0L
    var framesSent = 0L; private set
    var prerollSent = 0L; private set

    val bytesPerFrame: Int get() = sampleRate * frameMs / 1000 * 2

    @Synchronized fun arm(fromMs: Long) {
        if (state == State.STREAMING) return
        state = State.ARMED
        this.fromMs = fromMs
        while (ring.isNotEmpty() && ring.first().tStartMs + frameMs <= fromMs) ring.removeFirst()
    }

    @Synchronized fun release() { ring.clear(); state = State.OFF }

    /** ptt_down: the ring goes out first, oldest first, then live frames. */
    @Synchronized fun open() {
        if (state == State.STREAMING) return
        val pre = ring.toList(); ring.clear()
        state = State.STREAMING
        for (f in pre) emit(f, preroll = true)
    }

    @Synchronized fun close() { ring.clear(); state = State.OFF }

    @Synchronized fun onFrame(f: PcmFrame) {
        when (state) {
            State.OFF -> {}
            State.ARMED -> {
                if (f.tStartMs + frameMs <= fromMs) return
                ring.addLast(f)
                val cap = (ringMs + frameMs - 1) / frameMs
                while (ring.size > cap) ring.removeFirst()
            }
            State.STREAMING -> emit(f, preroll = false)
        }
    }

    @Synchronized fun ringSize(): Int = ring.size

    private fun emit(f: PcmFrame, preroll: Boolean) {
        val h = buildJsonObject {
            put("stream", "audio.up"); put("seq", seq++); put("ts_ms", wallMs()); put("codec", "pcm_s16le")
            put("sr", sampleRate); put("ch", 1); put("preroll", preroll)
        }
        framesSent++
        if (preroll) prerollSent++
        send(h, f.pcm)
    }
}
