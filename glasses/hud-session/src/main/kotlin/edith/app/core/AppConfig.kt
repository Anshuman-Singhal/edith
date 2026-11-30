package edith.app.core

/**
 * Provisioning (C76, PLAN §3.8): everything comes from adb intent extras, is persisted in
 * SharedPreferences, and survives restarts. Only the keys given are stored; every other key takes
 * its default from this class, so a default retuned later reaches devices already provisioned
 * (R2-2). An empty value (`--es k ""`) removes that key. Every device-specific default is
 * UNVERIFIED and overridable:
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
 * provisioning, so a reinstall that wipes SharedPreferences gets them back; `--extra k=` drops one
 * there and on the device (GLS-10). Prefs written before [PREFS_SCHEMA] 2 held every default
 * frozen; [migrate] drops those, and `temple_confirm` (GLS-16).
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
        rawVerticalSlides = FsmConfig.rawVertical(slideAxes, xOnlyPad),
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
            fun s(k: String) = m[k]?.trim()?.takeIf { it.isNotEmpty() }   // empty = default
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

        /** 1 (or absent): every APK before R2-2, which stored the whole merged config; 2: only given keys. */
        const val PREFS_SCHEMA = 2

        /** What schema-1 APKs stored for a key they were not given: the defaults of every build that wrote it. */
        private val SCHEMA1_DEFAULTS: Map<String, Set<String>> = mapOf(
            "eyes" to setOf("auto"), "dx" to setOf("0.0"), "ptt" to setOf("hold"), "input_source" to setOf("auto"),
            "slide_invert" to setOf("false"), "slide_axes" to setOf("auto"), "bt_keys" to setOf("79,85,126,127,139"),
            "mic_source" to setOf("VOICE_RECOGNITION"), "audio_source_record" to setOf("voice_recognition"),
            "declination_deg" to setOf("0.0"), "pose_remap" to setOf("ar"), "fps" to setOf("20"), "two_finger_min_ms" to setOf("250"),
            "hold_ms" to setOf("300"), "tap_gap_ms" to setOf("300"), "max_press_ms" to setOf("8000"), "src" to setOf("glasses-01"),
            "click_sound_type" to setOf("-1"), "key_gestures" to setOf("false"), "debug" to setOf("false"),
        )

        /**
         * Stored prefs of schema [from] → schema [PREFS_SCHEMA]: drop empty values and values equal to a
         * schema-1 default (they were frozen, not chosen), and `temple_confirm`, which the first APK
         * stored as `true`: it goes back to the default `false` until provisioning sets it after T7 (GLS-16).
         */
        fun migrate(stored: Map<String, String>, from: Int): Map<String, String> = if (from >= PREFS_SCHEMA) stored else
            stored.filter { (k, v) -> k != "temple_confirm" && v.isNotBlank() && v !in SCHEMA1_DEFAULTS[k].orEmpty() }

        /** The stored keys after a provisioning: [stored] (none on `reset`) plus the given known keys; an empty value removes one. */
        fun provision(stored: Map<String, String>, extras: Map<String, String?>): Map<String, String> {
            val reset = extras["reset"]?.trim()?.lowercase() in setOf("true", "1", "yes")
            val out = LinkedHashMap(if (reset) emptyMap() else stored)
            for ((k, v) in extras) if (k in KEYS && v != null) { if (v.isBlank()) out.remove(k) else out[k] = v }
            return out
        }

        /** Stored values overlaid with any provided extras (only keys that are present change). */
        fun merge(stored: Map<String, String?>, extras: Map<String, String?>): AppConfig =
            fromMap(provision(stored.filterValues { it != null }.mapValues { it.value!! }, extras))
    }
}
