package edith.app.core

import edith.hud.HeadPose
import edith.hud.HudGeo
import edith.hud.HudJson
import edith.platform.PowerSample
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import kotlinx.serialization.json.putJsonObject

/** Wire bodies sent by the glasses (interfaces §2–§3, schemas/v1). */
object Wire {
    fun envelope(type: String, body: JsonObject, src: String, seq: Long, tsMs: Long): String = buildJsonObject {
        put("v", 1); put("type", type); put("id", java.util.UUID.randomUUID().toString()); put("ts_ms", tsMs); put("src", src); put("seq", seq)
        put("body", body)
    }.toString()

    /** [role] is `glasses` on the APK and `emulator` on the desktop emulator (same session code, S1). */
    data class Device(val model: String, val fingerprint: String, val sdkInt: Int, val role: String = "glasses")

    fun hello(cfg: AppConfig, device: Device, comp: Composition?): JsonObject = buildJsonObject {
        put("role", device.role)
        putJsonArray("proto") { add(JsonPrimitive(1)) }
        put("token", cfg.token)
        putJsonObject("device") { put("model", device.model); put("fingerprint", device.fingerprint); put("sdk_int", device.sdkInt) }
        putJsonObject("display") {
            val c = comp
            put("win_w", c?.winW ?: 1280); put("win_h", c?.winH ?: 480)
            put("eye_w", c?.eyeW ?: 640); put("eye_h", c?.eyeH ?: 480)
            put("eyes", c?.mode?.wire ?: "sbs")
        }
        putJsonObject("input") { put("ptt", cfg.ptt.wire); put("temple_confirm", cfg.templeConfirm) }
        putJsonObject("caps") { putJsonArray("inference") {}; put("camera", false); put("tts", false) }
    }

    fun voiceSession(sessionId: String, trigger: String, reason: String? = null): JsonObject = buildJsonObject {
        put("session_id", sessionId); put("trigger", trigger); reason?.let { put("reason", it) }
    }

    fun headPose(p: Pose): JsonObject = HudJson.encodeToJsonElement(HeadPose.serializer(), HeadPose(
        p.yawDeg, p.pitchDeg, p.rollDeg, HudGeo.wrap360(p.headingDeg), p.headingUncDeg.coerceAtLeast(0.0), p.source)).jsonObject

    val THERMAL = listOf("NONE", "LIGHT", "MODERATE", "SEVERE", "CRITICAL", "EMERGENCY", "SHUTDOWN")

    fun thermalLevel(s: String?): Int = THERMAL.indexOf(s?.uppercase()).coerceAtLeast(0)

    /** `glasses.telemetry` 1 Hz. Missing platform values become 0; NaN headroom is null (schema). */
    fun telemetry(p: PowerSample?, fps: Double, decodeP95: Double, rttMs: Double?): JsonObject = buildJsonObject {
        put("battery_pct", (p?.levelPct ?: 0).coerceIn(0, 100))
        put("current_ua", p?.currentNowUa ?: 0L)
        put("voltage_mv", (p?.voltageMv ?: 0).coerceAtLeast(0))
        put("temp_c", p?.temperatureC ?: 0.0)
        put("thermal_status", thermalLevel(p?.thermalStatus))
        val hr = p?.thermalHeadroom
        if (hr == null || hr.isNaN()) put("thermal_headroom", JsonNull) else put("thermal_headroom", hr.toDouble())
        put("fps", fps.coerceAtLeast(0.0)); put("decode_ms_p95", decodeP95.coerceAtLeast(0.0)); put("rtt_ms", (rttMs ?: 0.0).coerceAtLeast(0.0))
        put("usb_connected", p?.plugged == "usb")
    }
}
