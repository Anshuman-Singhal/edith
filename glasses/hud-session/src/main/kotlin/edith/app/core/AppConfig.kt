package edith.app.core

/**
 * Provisioning (C76, PLAN §3.8): everything comes from adb intent extras, is persisted in
 * SharedPreferences, and survives restarts. Every device-specific default is UNVERIFIED and
 * overridable:
 *
 *   adb shell am start -n edith.glasses/edith.app.HudActivity \
 *     --es ws ws://<laptop>:7400/v1/ws --es token <T> [--es eyes auto|sbs|mono] [--es dx 0]
 *     [--es ptt hold|toggle|bt_key] [--es temple_confirm true] [--es input_source auto|raw|sdk]
 *     [--es slide_invert false] [--es touch_slop_px 8] [--es bt_keys 79,85,126,127,139]
 *     [--es mic_source VOICE_RECOGNITION] [--es audio_source_record <value>|none]
 *     [--es declination_deg 0] [--es pose_remap ar|none] [--es fps 20] [--es two_finger_min_ms 250]
 *     [--es hold_ms 300] [--es tap_gap_ms 300] [--es src glasses-01] [--es click_sound_type -1]
 *     [--es reset true]
 *
 * Values may be given with --es, --ei, --ef or --ez; they are stored as strings.
 */
data class AppConfig(
    val ws: String = "",
    val token: String = "",
    val eyes: String = "auto",
    val dx: Float = 0f,
    val ptt: PttMode = PttMode.HOLD,
    val templeConfirm: Boolean = true,
    val inputSource: String = "auto",
    val slideInvert: Boolean = false,
    val touchSlopPx: Float? = null,
    val btKeys: Set<Int> = FsmConfig().btKeys,
    val micSource: String = "VOICE_RECOGNITION",
    /** RayNeo `AudioManager.setParameters("audio_source_record=<v>")` voice mode; the X3 string is UNVERIFIED (T9). */
    val audioSourceRecord: String = "voice_recognition",
    val declinationDeg: Double = 0.0,
    val poseRemap: String = "ar",
    val fps: Int = 20,
    val twoFingerMinMs: Long = 250,
    val holdMs: Long = 300,
    val tapGapMs: Long = 300,
    val src: String = "glasses-01",
    /** RayNeo `toggleSoundEffect(type, on)` while PTT is armed; -1 leaves the SDK click sound alone (UNVERIFIED). */
    val clickSoundType: Int = -1,
) {
    val provisioned: Boolean get() = ws.startsWith("ws://") || ws.startsWith("wss://")

    fun fsm(slopDefault: Float): FsmConfig = FsmConfig(
        pttMode = ptt, holdMs = holdMs, tapGapMs = tapGapMs, slopPx = touchSlopPx ?: slopDefault,
        slideInvertX = slideInvert, twoFingerMinMs = twoFingerMinMs, classifyTaps = inputSource != "sdk", btKeys = btKeys,
    )

    fun toMap(): Map<String, String> = linkedMapOf(
        "ws" to ws, "token" to token, "eyes" to eyes, "dx" to dx.toString(), "ptt" to ptt.wire,
        "temple_confirm" to templeConfirm.toString(), "input_source" to inputSource, "slide_invert" to slideInvert.toString(),
        "touch_slop_px" to (touchSlopPx?.toString() ?: ""), "bt_keys" to btKeys.sorted().joinToString(","),
        "mic_source" to micSource, "audio_source_record" to audioSourceRecord, "declination_deg" to declinationDeg.toString(),
        "pose_remap" to poseRemap, "fps" to fps.toString(), "two_finger_min_ms" to twoFingerMinMs.toString(),
        "hold_ms" to holdMs.toString(), "tap_gap_ms" to tapGapMs.toString(), "src" to src,
        "click_sound_type" to clickSoundType.toString(),
    )

    /** For logs and the on-screen status: the token is never shown. */
    fun redacted(): Map<String, String> = toMap() + ("token" to if (token.isEmpty()) "" else "***")

    companion object {
        val KEYS: List<String> = AppConfig().toMap().keys.toList()

        fun fromMap(m: Map<String, String?>): AppConfig {
            val d = AppConfig()
            fun s(k: String) = m[k]?.trim()
            fun b(k: String, def: Boolean) = s(k)?.lowercase()?.let { it == "true" || it == "1" || it == "yes" } ?: def
            return AppConfig(
                ws = s("ws") ?: d.ws,
                token = s("token") ?: d.token,
                eyes = s("eyes")?.lowercase()?.takeIf { it in setOf("auto", "sbs", "mono") } ?: d.eyes,
                dx = s("dx")?.toFloatOrNull() ?: d.dx,
                ptt = s("ptt")?.let { PttMode.of(it) } ?: d.ptt,
                templeConfirm = b("temple_confirm", d.templeConfirm),
                inputSource = s("input_source")?.lowercase()?.takeIf { it in setOf("auto", "raw", "sdk") } ?: d.inputSource,
                slideInvert = b("slide_invert", d.slideInvert),
                touchSlopPx = s("touch_slop_px")?.toFloatOrNull()?.takeIf { it > 0 },
                btKeys = s("bt_keys")?.split(',')?.mapNotNull { it.trim().toIntOrNull() }?.toSet()?.takeIf { it.isNotEmpty() } ?: d.btKeys,
                micSource = s("mic_source")?.takeIf { it.isNotEmpty() } ?: d.micSource,
                audioSourceRecord = s("audio_source_record") ?: d.audioSourceRecord,
                declinationDeg = s("declination_deg")?.toDoubleOrNull() ?: d.declinationDeg,
                poseRemap = s("pose_remap")?.lowercase()?.takeIf { it in setOf("ar", "none") } ?: d.poseRemap,
                fps = s("fps")?.toIntOrNull()?.coerceIn(1, 30) ?: d.fps,   // vendor rule: ≤30 fps
                twoFingerMinMs = s("two_finger_min_ms")?.toLongOrNull()?.coerceAtLeast(0) ?: d.twoFingerMinMs,
                holdMs = s("hold_ms")?.toLongOrNull()?.coerceIn(100, 2000) ?: d.holdMs,
                tapGapMs = s("tap_gap_ms")?.toLongOrNull()?.coerceIn(100, 1000) ?: d.tapGapMs,
                src = s("src")?.takeIf { it.isNotEmpty() } ?: d.src,
                clickSoundType = s("click_sound_type")?.toIntOrNull() ?: d.clickSoundType,
            )
        }

        /** Stored values overlaid with any provided extras (only keys that are present change). */
        fun merge(stored: Map<String, String?>, extras: Map<String, String?>): AppConfig {
            if (extras["reset"]?.lowercase() in setOf("true", "1", "yes")) return fromMap(extras.filterKeys { it in KEYS })
            return fromMap(stored + extras.filterKeys { it in KEYS })
        }
    }
}
