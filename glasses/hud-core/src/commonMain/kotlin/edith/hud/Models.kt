package edith.hud

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject

// v1 wire models (schemas/v1, docs/spec/interfaces.md §2–§4). Field names are the wire names;
// optional fields are nullable with a null default and are omitted on encode (explicitNulls=false).
// Fields typed `x|null` in the schema (alert.bearing_deg …, status.companion_battery_pct) are
// always encoded by [toJsonElement].

val HudJson: Json = Json {
    ignoreUnknownKeys = true // additive fields are minor (interfaces §1)
    explicitNulls = false
    encodeDefaults = true
}

@Serializable enum class Mode { @SerialName("day") DAY, @SerialName("night") NIGHT }
@Serializable enum class Declutter { @SerialName("full") FULL, @SerialName("min") MIN, @SerialName("warn") WARN }
@Serializable enum class Tier { @SerialName("advisory") ADVISORY, @SerialName("caution") CAUTION, @SerialName("warning") WARNING }
@Serializable enum class LinkState { @SerialName("ok") OK, @SerialName("degraded") DEGRADED, @SerialName("lost") LOST }
@Serializable enum class TakState { @SerialName("ok") OK, @SerialName("degraded") DEGRADED, @SerialName("lost") LOST, @SerialName("off") OFF }
@Serializable enum class GpsState { @SerialName("ok") OK, @SerialName("sim") SIM, @SerialName("none") NONE }
@Serializable enum class EntityKind {
    @SerialName("self") SELF, @SerialName("friend") FRIEND, @SerialName("own_drone") OWN_DRONE,
    @SerialName("unknown") UNKNOWN, @SerialName("hostile") HOSTILE, @SerialName("point") POINT,
}
@Serializable enum class CaretStyle {
    @SerialName("friend") FRIEND, @SerialName("own_drone") OWN_DRONE, @SerialName("unknown") UNKNOWN,
    @SerialName("warning") WARNING, @SerialName("point") POINT,
}
@Serializable enum class ConfirmWith { @SerialName("voice") VOICE, @SerialName("touch_temple") TOUCH_TEMPLE, @SerialName("touch_companion") TOUCH_COMPANION }
@Serializable enum class ProposalState {
    @SerialName("await_confirm") AWAIT_CONFIRM, @SerialName("lockout") LOCKOUT, @SerialName("sent") SENT,
    @SerialName("acked") ACKED, @SerialName("no_ack") NO_ACK, @SerialName("not_sent_timeout") NOT_SENT_TIMEOUT,
    @SerialName("cancelled") CANCELLED,
}
@Serializable enum class VoiceState {
    @SerialName("idle") IDLE, @SerialName("listening") LISTENING, @SerialName("processing") PROCESSING,
    @SerialName("await_confirm") AWAIT_CONFIRM, @SerialName("say_again") SAY_AGAIN, @SerialName("muted") MUTED,
    @SerialName("offline") OFFLINE,
}
@Serializable enum class Cls { @SerialName("person") PERSON, @SerialName("vehicle") VEHICLE, @SerialName("other") OTHER }

@Serializable data class Operator(val lat: Double, val lon: Double, val heading_deg: Double, val heading_unc_deg: Double)

@Serializable data class Status(
    val tak: TakState, val gps: GpsState, val companion_battery_pct: Double?, val data_age_ms: Long, val rec: Boolean,
)

@Serializable data class AssetChip(
    val asset_id: String, val chip: String, val mode_label: String, val battery_pct: Double,
    val link: LinkState, val task_label: String, val dll_countdown_s: Double? = null,
)

@Serializable data class MapEntity(
    val ref: String, val kind: EntityKind, val marked: Boolean, val rel_e_m: Double, val rel_n_m: Double,
    val age_ms: Long, val stale: Boolean, val heading_deg: Double? = null, val label: String? = null,
)

@Serializable data class Cluster(val rel_e_m: Double, val rel_n_m: Double, val count: Int)
@Serializable data class Minimap(val range_m: Double, val entities: List<MapEntity>, val clusters: List<Cluster>)
@Serializable data class Caret(val ref: String, val bearing_deg: Double, val style: CaretStyle)
@Serializable data class Tape(val carets: List<Caret>)
@Serializable data class Queue(val count: Int, val warning: Int, val caution: Int, val advisory: Int)

@Serializable data class AlertView(
    val alert_id: String, val tier: Tier, val label: String,
    val bearing_deg: Double?, val range_m: Double?, val ce_m: Double?,
    val row2: String, val row3: String, val gesture_dismiss: Boolean,
    val shown_since_ms: Long, val flash_until_ms: Long, val queue: Queue,
)

@Serializable data class ProposalView(
    val proposal_id: String, val rows: List<String>, val expires_in_ms: Long, val lockout_in_ms: Long,
    val confirm_with: List<ConfirmWith>, val state: ProposalState,
    /** SENT: seconds to the target at the state's receipt (`SENT · ETA 2 min`), counted down locally. */
    val eta_s: Long? = null,
    /** Alerts waiting behind the card (the covered banner included), drawn as `+N` on the card. */
    val queue: Queue? = null,
)

@Serializable data class ToastView(val text: String, val tier: Tier, val until_in_ms: Long)
@Serializable data class UndoView(val alert_id: String, val until_in_ms: Long)
@Serializable data class InsetBox(val alias: String, val cls: Cls, val bbox_norm: List<Double>)

@Serializable data class InsetView(
    val stream: String, val label: String, val frame_age_ms: Long, val pinned: Boolean,
    val boxes: List<InsetBox>, val crop_stream: String? = null,
)

@Serializable data class Voice(val state: VoiceState, val partial: String? = null, val last_heard: String? = null)

@Serializable data class HudState(
    val seq: Long, val ts_ms: Long, val mode: Mode, val declutter: Declutter, val quiet: Boolean,
    val operator: Operator, val status: Status, val assets: List<AssetChip>, val minimap: Minimap,
    val tape: Tape, val voice: Voice,
    val alert: AlertView? = null, val proposal: ProposalView? = null, val toast: ToastView? = null,
    val undo: UndoView? = null, val inset: InsetView? = null,
) {
    /** Schema rules kotlinx.serialization cannot express (enums/required/types are enforced by decoding). */
    fun validate(): HudState {
        require(seq >= 0 && ts_ms >= 0) { "seq/ts_ms must be ≥0" }
        require(operator.heading_deg >= 0 && operator.heading_deg < 360) { "heading_deg out of range" }
        require(minimap.range_m > 0) { "minimap.range_m must be >0" }
        assets.forEach { require(CHIP.matches(it.chip)) { "bad chip ${it.chip}" } }
        minimap.clusters.forEach { require(it.count >= 2) { "cluster count <2" } }
        alert?.let {
            require(LABEL.matches(it.label)) { "alert.label ${it.label} is not in the enum (C102)" }
            require(!(it.tier == Tier.WARNING && it.gesture_dismiss)) { "WARNING alerts have gesture_dismiss=false" }
            require(it.bearing_deg == null || (it.bearing_deg >= 0 && it.bearing_deg < 360)) { "alert.bearing_deg" }
        }
        proposal?.let {
            require(it.rows.size == 2) { "proposal.rows has exactly 2" }
            require(it.confirm_with.toSet().size == it.confirm_with.size) { "confirm_with unique" }
            require(it.eta_s == null || it.eta_s >= 0) { "proposal.eta_s must be ≥0" }
        }
        toast?.let { require(it.text.isNotEmpty()) { "toast.text empty" } }
        inset?.let { i -> i.boxes.forEach { b -> require(b.bbox_norm.size == 4 && b.bbox_norm.all { it in 0.0..1.0 }) { "bbox_norm" } } }
        return this
    }

    companion object {
        private val CHIP = Regex("^D[1-9]$")
        val LABEL = Regex("^(PERSON|VEHICLE|GEOFENCE|TEAMMATE|TAK LINK|D[1-9] (LINK|BATT|TASK)|[1-9][0-9]? NEW)$")

        fun parse(json: String): HudState = HudJson.decodeFromString(serializer(), json).validate()
        fun parse(json: JsonElement): HudState = HudJson.decodeFromJsonElement(serializer(), json).validate()
    }
}

/** Wire JSON: optional fields omitted, `x|null` fields always present (null when absent). */
fun HudState.toJsonElement(): JsonObject {
    fun fill(obj: JsonObject, keys: List<String>) = JsonObject(obj + keys.filter { it !in obj }.associateWith { JsonNull })
    var o = HudJson.encodeToJsonElement(HudState.serializer(), this).jsonObject
    o = JsonObject(o + ("status" to fill(o.getValue("status").jsonObject, listOf("companion_battery_pct"))))
    o["alert"]?.let { o = JsonObject(o + ("alert" to fill(it.jsonObject, listOf("bearing_deg", "range_m", "ce_m")))) }
    return o
}

fun HudState.toJson(): String = toJsonElement().toString()

/** `head.pose` 10 Hz (interfaces §3). */
@Serializable data class HeadPose(
    val yaw_deg: Double, val pitch_deg: Double, val roll_deg: Double, val heading_deg: Double,
    val heading_unc_deg: Double, val source: String,
)

// ---- hud.event (C48, C105) and the envelope ----

@Serializable enum class HudEventKind {
    @SerialName("inset_open") INSET_OPEN, @SerialName("inset_close") INSET_CLOSE,
    @SerialName("alert_shown") ALERT_SHOWN, @SerialName("alert_cleared") ALERT_CLEARED,
    @SerialName("card_shown") CARD_SHOWN, @SerialName("card_cleared") CARD_CLEARED,
}

@Serializable data class HudEvent(val kind: HudEventKind, val ref: String, val ts_ms: Long)

@Serializable data class Envelope(
    val v: Int, val type: String, val id: String, val ts_ms: Long, val src: String, val seq: Long,
    val body: JsonObject,
)
