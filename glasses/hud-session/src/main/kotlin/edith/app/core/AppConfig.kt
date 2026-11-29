package edith.app.core

/**
 * Provisioning (C76, PLAN §3.8): everything comes from adb intent extras, is persisted in
 * SharedPreferences, and survives restarts. Every device-specific default is UNVERIFIED and
 * overridable:
 *
 *   adb shell am start -n edith.glasses/edith.app.HudActivity \
 *     --es ws ws://<laptop>:7400/v1/ws --es token <T> [--es eyes auto|sbs|mono] [--es dx 0]
 *     [--es ptt hold|toggle|bt_key] [--es temple_confirm false] [--es input_source auto|raw|sdk]
 *     [--es slide_invert false] [--es slide_axes auto|x|xy] [--es touch_slop_px <px>]
 *     [--es bt_keys 79,85,126,127,139] [--es mic_source VOICE_RECOGNITION] [--es audio_source_record <value>|none]
 *     [--es declination_deg 0] [--es pose_remap ar|none|<a>,<b>] [--es fps 20] [--es two_finger_min_ms 250]
 *     [--es hold_ms 300] [--es tap_gap_ms 300] [--es max_press_ms 8000] [--es src glasses-01]
 *     [--es click_sound_type -1] [--es key_gestures false] [--es debug false] [--es reset true]
 *
 * Values may be given with --es, --ei, --ef or --ez; they are stored as strings. `tools/bringup.sh
 * --hud --extra k=v` keeps overrides in runs/bringup/hud_overrides.json and re-sends them on every
 * provisioning, so a reinstall that wipes SharedPreferences gets them back (GLS-10).
 *
 * Device-dependent defaults ([DeviceDefaults]): `touch_slop_px` unset = max(ViewConfiguration slop,
 * the vendor SDK's tap/slide threshold); `slide_axes=auto` = `x` on the RayNeo X3 (its temple pad
 * reports X only, so slide_up/down come from the vendor classifier) and `xy` elsewhere.
 */
data class AppConfig(
    val ws: String = "",
    val token: String = "",
    val eyes: String = "auto",
    val dx: Float = 0f,
    val ptt: PttMode = PttMode.HOLD,
    /** Advertised in the hello; true only by provisioning after T7 passes (the companion gate is off until then, GLS-16). */
    val templeConfirm: Boolean = false,
    val inputSource: String = "auto",
    val slideInvert: Boolean = false,
    /** `x`: raw classifies fwd/back only and slide_up/down come from the vendor; `xy`: raw does both; `auto`: by device. */
    val slideAxes: String = "auto",
    val touchSlopPx: Float? = null,
    val btKeys: Set<Int> = FsmConfig().btKeys,
    val micSource: String = "VOICE_RECOGNITION",
    /** RayNeo `AudioManager.setParameters("audio_source_record=<v>")` voice mode; the X3 string is UNVERIFIED (T9). */
    val audioSourceRecord: String = "voice_recognition",
    val declinationDeg: Double = 0.0,
    /** `ar` (= `x,z`: display facing the wearer), `none`, or any `<a>,<b>` of x|-x|y|-y|z|-z on two different axes. */
    val poseRemap: String = "ar",
    val fps: Int = 20,
    val twoFingerMinMs: Long = 250,
    val holdMs: Long = 300,
    val tapGapMs: Long = 300,
    /** Hold and BT PTT cap (the toggle cap is 8 s too, GLS-3). */
    val maxPressMs: Long = 8000,
    val src: String = "glasses-01",
    /** RayNeo `toggleSoundEffect(type, on)` while PTT is armed; -1 leaves the SDK click sound alone (UNVERIFIED). */
    val clickSoundType: Int = -1,
    /** The selftest's key fallbacks (ENTER = tap, DEL/ESC = double tap, DPAD = slides) also drive the HUD (GLS-14). */
    val keyGestures: Boolean = false,
    /** Draw the debug overlay: input source, slop, mic source, last FSM outputs (GLS-4). */
    val debug: Boolean = false,
) {
    val provisioned: Boolean get() = ws.startsWith("ws://") || ws.startsWith("wss://")

    fun fsm(slopDefault: Float, xOnlyPad: Boolean = false): FsmConfig = FsmConfig(
        pttMode = ptt, holdMs = holdMs, tapGapMs = tapGapMs, slopPx = touchSlopPx ?: slopDefault,
        slideInvertX = slideInvert, twoFingerMinMs = twoFingerMinMs, classifyTaps = inputSource != "sdk", btKeys = btKeys,
        rawVerticalSlides = when (slideAxes) { "x" -> false; "xy" -> true; else -> !xOnlyPad },
        maxPressMs = maxPressMs, toggleCapMs = maxPressMs,
    )

    fun toMap(): Map<String, String> = linkedMapOf(
        "ws" to ws, "token" to token, "eyes" to eyes, "dx" to dx.toString(), "ptt" to ptt.wire,
        "temple_confirm" to templeConfirm.toString(), "input_source" to inputSource, "slide_invert" to slideInvert.toString(),
        "slide_axes" to slideAxes,
        "touch_slop_px" to (touchSlopPx?.toString() ?: ""), "bt_keys" to btKeys.sorted().joinToString(","),
        "mic_source" to micSource, "audio_source_record" to audioSourceRecord, "declination_deg" to declinationDeg.toString(),
        "pose_remap" to poseRemap, "fps" to fps.toString(), "two_finger_min_ms" to twoFingerMinMs.toString(),
        "hold_ms" to holdMs.toString(), "tap_gap_ms" to tapGapMs.toString(), "max_press_ms" to maxPressMs.toString(), "src" to src,
        "click_sound_type" to clickSoundType.toString(), "key_gestures" to keyGestures.toString(), "debug" to debug.toString(),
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
                slideAxes = s("slide_axes")?.lowercase()?.takeIf { it in setOf("auto", "x", "xy") } ?: d.slideAxes,
                touchSlopPx = s("touch_slop_px")?.toFloatOrNull()?.takeIf { it > 0 },
                btKeys = s("bt_keys")?.split(',')?.mapNotNull { it.trim().toIntOrNull() }?.toSet()?.takeIf { it.isNotEmpty() } ?: d.btKeys,
                micSource = s("mic_source")?.takeIf { it.isNotEmpty() } ?: d.micSource,
                audioSourceRecord = s("audio_source_record") ?: d.audioSourceRecord,
                declinationDeg = s("declination_deg")?.toDoubleOrNull() ?: d.declinationDeg,
                poseRemap = s("pose_remap")?.lowercase()?.replace(" ", "")?.takeIf { validRemap(it) } ?: d.poseRemap,
                fps = s("fps")?.toIntOrNull()?.coerceIn(1, 30) ?: d.fps,   // vendor rule: ≤30 fps
                twoFingerMinMs = s("two_finger_min_ms")?.toLongOrNull()?.coerceAtLeast(0) ?: d.twoFingerMinMs,
                holdMs = s("hold_ms")?.toLongOrNull()?.coerceIn(100, 2000) ?: d.holdMs,
                tapGapMs = s("tap_gap_ms")?.toLongOrNull()?.coerceIn(100, 1000) ?: d.tapGapMs,
                maxPressMs = s("max_press_ms")?.toLongOrNull()?.coerceIn(1000, 30_000) ?: d.maxPressMs,
                src = s("src")?.takeIf { it.isNotEmpty() } ?: d.src,
                clickSoundType = s("click_sound_type")?.toIntOrNull() ?: d.clickSoundType,
                keyGestures = b("key_gestures", d.keyGestures),
                debug = b("debug", d.debug),
            )
        }

        private val AXES = listOf("x", "-x", "y", "-y", "z", "-z")

        /** `ar`, `none`, or `<a>,<b>` with a and b on different device axes (SensorManager.remapCoordinateSystem). */
        fun validRemap(s: String): Boolean {
            if (s == "ar" || s == "none") return true
            val p = s.split(',')
            return p.size == 2 && p.all { it in AXES } && p[0].trimStart('-') != p[1].trimStart('-')
        }

        /** Stored values overlaid with any provided extras (only keys that are present change). */
        fun merge(stored: Map<String, String?>, extras: Map<String, String?>): AppConfig {
            if (extras["reset"]?.lowercase() in setOf("true", "1", "yes")) return fromMap(extras.filterKeys { it in KEYS })
            return fromMap(stored + extras.filterKeys { it in KEYS })
        }
    }
}
