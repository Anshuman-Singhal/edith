package edith.selftest.tests

import android.content.Context
import android.media.AudioManager
import android.speech.tts.TextToSpeech
import edith.platform.Gesture
import edith.platform.GestureEvent
import edith.selftest.Screen
import edith.selftest.SelfTestActivity
import edith.selftest.proto.B6Prompt
import edith.selftest.proto.B6Prompts
import edith.selftest.proto.Status
import edith.selftest.proto.T9Client
import edith.selftest.proto.T9Segment
import edith.selftest.proto.WsSession
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * B4 (TESTS.md §Additions): TextToSpeech engines and speaker bleed into the mic. Records
 * `b4_s` (default 5) seconds of VOICE_RECOGNITION in silence, then the same while TTS speaks a
 * read-back; bleed = level(playback) − level(silence). WAVs go to the peer (test=b4) and locally.
 */
class B4TtsBleed(ctx: SelfTestActivity) : Screen(ctx, "B4", "TTS and speaker bleed") {
    private val secs get() = ctx.intExtra("b4_s", 5).takeIf { it > 0 } ?: 5
    @Volatile private var line = ""
    private var tts: TextToSpeech? = null

    override fun intro() = listOf("Lists the TTS engines, records $secs s of silence, then $secs s while the glasses speak.",
        "Keep quiet. Peer: " + (ctx.peer?.wsUrl ?: "none — WAVs saved on the glasses only"))

    override fun status() = if (phase == Phase.DONE) listOf("Result: ${result?.status?.wire?.uppercase()}",
        "engines ${result?.metrics?.get("tts_engines")}", "bleed ${result?.metrics?.get("bleed_db")} dB over silence", "TAP = next") else listOf(line)

    override fun start() {
        val r = newResult()
        background("run") {
            val ready = CountDownLatch(1); var initStatus = -99
            ctx.runOnUiThread { tts = TextToSpeech(ctx) { s -> initStatus = s; ready.countDown() } }
            ready.await(5, TimeUnit.SECONDS)
            val t = tts
            r.metrics["tts_init"] = if (initStatus == TextToSpeech.SUCCESS) "success" else "status $initStatus"
            r.metrics["tts_engines"] = t?.engines?.map { "${it.name} (${it.label})" }
            r.metrics["tts_default_engine"] = t?.defaultEngine
            val am = ctx.getSystemService(Context.AUDIO_SERVICE) as AudioManager
            r.metrics["music_volume"] = "${am.getStreamVolume(AudioManager.STREAM_MUSIC)}/${am.getStreamMaxVolume(AudioManager.STREAM_MUSIC)}"
            save()
            val client = T9Client(ctx.peer, localDir = File(ctx.runDir, "b4"), test = "b4")
            val ws: WsSession? = try { client.open() } catch (e: Throwable) { r.error("peer", e); null }
            val open = { src: String, rate: Int, ch: Int -> ctx.platform.mic.open(src, rate, ch) }
            try {
                line = "Recording SILENCE $secs s"
                val sil = client.runSegment(T9Segment("b4_silence", "VOICE_RECOGNITION", secs.toDouble(), "silence", mapOf("set" to "b4")), ws, open)
                line = "Recording while SPEAKING $secs s"
                val phrase = "Drone two, orbit grid four three four seven eight zero eight three, altitude eighty. Confirm?"
                ctx.runOnUiThread { t?.speak(phrase, TextToSpeech.QUEUE_FLUSH, null, "b4") }
                val play = client.runSegment(T9Segment("b4_playback", "VOICE_RECOGNITION", secs.toDouble(), "playback",
                    mapOf("set" to "b4", "expect_text" to phrase)), ws, open)
                r.metrics["segments"] = listOf(sil, play)
                val a = sil["rms_dbfs"] as Double?; val b = play["rms_dbfs"] as Double?
                r.metrics["bleed_db"] = if (a != null && b != null) b - a else null
            } finally { runCatching { ws?.close() }; ctx.runOnUiThread { runCatching { tts?.shutdown() } } }
            finish(if (r.metrics["bleed_db"] == null) Status.FAIL else Status.MEASURED)
        }
    }

    override fun stop() { runCatching { tts?.shutdown() } }
}

/** B5: on-glasses ASR RTF needs an on-device ASR runtime (P1); the laptop baseline is score-voice. */
class B5AsrRtf(ctx: SelfTestActivity) : Screen(ctx, "B5", "On-glasses ASR RTF") {
    override fun intro() = listOf("SKIPPED on the glasses: no sherpa-onnx / Moonshine runtime in the selftest yet (P1).",
        "Laptop baseline: ./edith glasses score-voice on the B6 WAVs reports Moonshine RTF. TAP to record the skip.")
    override fun status() = listOf("Result: SKIPPED (recorded)", "TAP = next")
    override fun start() {
        val r = newResult()
        r.metrics["reason"] = "no on-device ASR runtime in the selftest APK (P1); laptop RTF via ./edith glasses score-voice"
        finish(Status.SKIPPED)
    }
}

/**
 * B6 real command set: per speaker and environment, the 100 prompts of registry/b6_commands.json,
 * one at a time. Setup: SLIDE = speaker S1..S9 / environment, TAP = OK; consent TAP = yes. Then
 * each prompt records (max 8 s) until TAP = next; 2×TAP = redo; SLIDE fwd = skip. One WAV per
 * prompt with its expected text and parse streams to the peer (test=b6) for score-voice.
 */
class B6Commands(ctx: SelfTestActivity) : Screen(ctx, "B6", "Real command set") {
    private val envs = listOf("indoor", "outdoor_wind")
    private val limit get() = ctx.intExtra("b6_prompts", 100).coerceIn(1, 100)
    private val prompts: List<B6Prompt> by lazy {
        runCatching { B6Prompts.parse(ctx.assets.open("b6_commands.json").bufferedReader().readText()) }.getOrDefault(emptyList())
    }
    @Volatile private var setup = 0          // 0 speaker, 1 env, 2 consent, 3 recording, 4 between sessions
    @Volatile private var speaker = 1
    @Volatile private var env = 0
    @Volatile private var k = 0
    @Volatile private var take = 0
    @Volatile private var recording = false
    @Volatile private var stopRec = false
    @Volatile private var redo = false
    private var client: T9Client? = null
    private var ws: WsSession? = null
    private val sessions = mutableListOf<MutableMap<String, Any?>>()
    private val worker = java.util.concurrent.Executors.newSingleThreadExecutor()

    override fun intro() = listOf("Each consenting speaker reads ${limit} commands, one per screen, indoors and outdoors in wind.",
        "TAP = next (saves), 2×TAP = redo, SLIDE fwd = skip. ${prompts.size} prompts loaded. Peer: ${ctx.peer?.wsUrl ?: "none (local WAVs only)"}")

    override fun status(): List<String> = when {
        phase == Phase.DONE -> listOf("Result: ${result?.status?.wire?.uppercase()}", "${sessions.size} sessions", "TAP = next")
        setup == 0 -> listOf("Speaker: S$speaker   (SLIDE to change, TAP = OK)", "Use a number, not a name.")
        setup == 1 -> listOf("Environment: ${envs[env]}   (SLIDE to change, TAP = OK)")
        setup == 2 -> listOf("S$speaker: consent to record your voice for the team's test set?", "TAP = yes   2×TAP = no")
        setup == 4 -> listOf("Session done. TAP = another speaker/environment   2×TAP = finish")
        else -> listOf("S$speaker ${envs[env]}  ${k + 1}/${limit}${if (take > 0) " (redo $take)" else ""}  ${if (recording) "● REC" else "…"}",
            "", prompts.getOrNull(k)?.text ?: "-", "", "TAP = next   2×TAP = redo   SLIDE fwd = skip")
    }

    override fun start() {
        newResult(); setup = 0; sessions.clear()
        if (prompts.isEmpty()) { result?.errors?.add("b6_commands.json missing from the APK assets"); finish(Status.ERROR) }
        save()
    }

    private fun current(): MutableMap<String, Any?> = sessions.last()

    private fun beginPrompt() {
        recording = false; stopRec = false
        val p = prompts[k]
        val seg = T9Segment("b6_S${speaker}_${envs[env]}_%03d".format(p.n) + (if (take > 0) "_r$take" else ""), "VOICE_RECOGNITION", 8.0, p.text,
            mapOf("set" to "b6", "speaker" to "S$speaker", "env" to envs[env], "consent" to true, "prompt" to p.n, "prompt_id" to p.id,
                "take" to take, "expect_text" to p.text, "expect" to p.expect))
        val c = client ?: return
        worker.execute {
            try {
                Thread.sleep(300)
                recording = true
                val out = c.runSegment(seg, ws, { src, rate, ch -> ctx.platform.mic.open(src, rate, ch) }) { stopRec }
                synchronized(sessions) {
                    @Suppress("UNCHECKED_CAST") (current()["segments"] as MutableList<Any?>) += mapOf("segment" to seg.name,
                        "samples" to out["samples"], "rms_dbfs" to out["rms_dbfs"], "peer_saved" to out["peer_saved"], "error" to out["error"])
                }
            } catch (t: Throwable) { result?.error("b6.record", t) } finally { recording = false }
            ctx.view.post { save() }
        }
    }

    private fun endPrompt(next: Boolean) {
        stopRec = true
        worker.execute { // after the recording finished
            ctx.view.post {
                if (redo) { redo = false; take++; beginPrompt(); return@post }
                take = 0
                if (next) k++
                if (k >= limit) { setup = 4; synchronized(sessions) { current()["completed"] = true }; save() } else beginPrompt()
            }
        }
    }

    override fun onGesture(e: GestureEvent): Boolean {
        if (phase != Phase.RUNNING) return false
        val g = e.gesture
        when (setup) {
            0 -> when (g) { Gesture.SLIDE_FORWARD -> speaker = speaker % 9 + 1; Gesture.SLIDE_BACKWARD -> speaker = (speaker + 7) % 9 + 1; Gesture.TAP -> setup = 1; else -> {} }
            1 -> when (g) { Gesture.SLIDE_FORWARD, Gesture.SLIDE_BACKWARD -> env = 1 - env; Gesture.TAP -> setup = 2; else -> {} }
            2 -> when (g) {
                Gesture.TAP -> {
                    sessions += linkedMapOf("speaker" to "S$speaker", "env" to envs[env], "consent" to true, "segments" to mutableListOf<Any?>())
                    if (client == null) {
                        client = T9Client(ctx.peer, localDir = File(ctx.runDir, "b6"), test = "b6")
                        worker.execute { ws = try { client?.open() } catch (t: Throwable) { result?.error("peer", t); null } }
                    }
                    setup = 3; k = 0; take = 0; beginPrompt()
                }
                Gesture.DOUBLE_TAP -> { sessions += linkedMapOf("speaker" to "S$speaker", "env" to envs[env], "consent" to false); setup = 4 }
                else -> {}
            }
            3 -> when (g) {
                Gesture.TAP -> endPrompt(true)
                Gesture.DOUBLE_TAP -> { redo = true; endPrompt(false) }
                Gesture.SLIDE_FORWARD -> { synchronized(sessions) { @Suppress("UNCHECKED_CAST") (current()["segments"] as MutableList<Any?>) += mapOf("skipped" to prompts[k].n) }; endPrompt(true) }
                else -> {}
            }
            4 -> when (g) { Gesture.TAP -> setup = 0; Gesture.DOUBLE_TAP -> complete(); else -> {} }
        }
        result?.metrics?.set("sessions", synchronized(sessions) { sessions.map { it.toMap() } })
        save()
        return true
    }

    private fun complete() {
        worker.execute { runCatching { ws?.close() }; ws = null }
        val r = result ?: return
        r.metrics["sessions"] = synchronized(sessions) { sessions.map { it.toMap() } }
        r.metrics["score_with"] = "./edith glasses score-voice runs/bringup/<ts>"
        finish(Status.MEASURED)
    }

    override fun stop() { stopRec = true; worker.execute { runCatching { ws?.close() } }; worker.shutdown() }
}
