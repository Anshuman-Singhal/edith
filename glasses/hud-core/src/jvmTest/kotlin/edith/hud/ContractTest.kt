package edith.hud

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.jsonObject
import java.io.File
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import kotlin.test.fail

/** Kotlin contract tests against the D1 fixtures (schemas/fixtures, C27). */
class ContractTest {
    private val fx = File(repoRoot, "schemas/fixtures")

    private fun files(kind: String, type: String) =
        (File(fx, "$kind/$type").listFiles { f -> f.extension == "json" } ?: emptyArray()).sorted()

    /** Structural equality with numbers compared by value (6 == 6.0); `_why`-style keys ignored. */
    private fun same(a: JsonElement, b: JsonElement, path: String = "$"): String? = when {
        a is JsonObject && b is JsonObject -> {
            val ka = a.keys.filterNot { it.startsWith("_") }.toSet(); val kb = b.keys.filterNot { it.startsWith("_") }.toSet()
            if (ka != kb) "$path keys ${ka - kb} vs ${kb - ka}" else ka.firstNotNullOfOrNull { same(a.getValue(it), b.getValue(it), "$path.$it") }
        }
        a is JsonArray && b is JsonArray ->
            if (a.size != b.size) "$path size" else a.indices.firstNotNullOfOrNull { same(a[it], b[it], "$path[$it]") }
        a is JsonNull || b is JsonNull -> if (a == b) null else "$path null"
        a is JsonPrimitive && b is JsonPrimitive -> {
            val da = a.doubleOrNull; val db = b.doubleOrNull
            if (!a.isString && !b.isString && da != null && db != null) { if (da == db) null else "$path $da != $db" }
            else if (a.content == b.content && a.isString == b.isString) null else "$path ${a.content} != ${b.content}"
        }
        else -> "$path type"
    }

    @Test fun everyValidHudStateRoundTrips() {
        val all = files("valid", "HudState") + (File(repoRoot, "companion/tests/hud/golden").listFiles()!!.filter { it.extension == "json" })
        assertTrue(all.size >= 3)
        for (f in all) {
            val raw = HudJson.parseToJsonElement(f.readText())
            val st = HudState.parse(raw)
            same(raw, st.toJsonElement())?.let { fail("${f.name}: round-trip differs at $it") }
            assertEquals(st, HudState.parse(st.toJson()), f.name)
        }
    }

    @Test fun everyInvalidHudStateIsRejected() {
        val bad = files("invalid", "HudState")
        assertTrue(bad.isNotEmpty())
        for (f in bad) {
            val ok = runCatching { HudState.parse(f.readText()) }.isSuccess
            assertTrue(!ok, "${f.name} should be rejected (${HudJson.parseToJsonElement(f.readText()).jsonObject["_why"]})")
        }
    }

    @Test fun hudEventAndEnvelopeFixturesRoundTrip() {
        for (f in files("valid", "hud.event")) {
            val raw = HudJson.parseToJsonElement(f.readText())
            val e = HudJson.decodeFromJsonElement(HudEvent.serializer(), raw)
            same(raw, HudJson.encodeToJsonElement(HudEvent.serializer(), e))?.let { fail("${f.name}: $it") }
        }
        for (f in files("valid", "envelope")) {
            val raw = HudJson.parseToJsonElement(f.readText())
            val env = HudJson.decodeFromJsonElement(Envelope.serializer(), raw)
            same(raw, HudJson.encodeToJsonElement(Envelope.serializer(), env))?.let { fail("${f.name}: $it") }
            when (env.type) {
                "hud.state" -> same(env.body, HudState.parse(env.body).toJsonElement())?.let { fail("${f.name} body: $it") }
                "hud.event" -> HudJson.decodeFromJsonElement(HudEvent.serializer(), env.body)
            }
        }
        for (f in files("valid", "input.event")) {
            val raw = HudJson.parseToJsonElement(f.readText())
            same(raw, HudJson.encodeToJsonElement(InputEvent.serializer(), HudJson.decodeFromJsonElement(InputEvent.serializer(), raw)))
                ?.let { fail("${f.name}: $it") }
        }
        for (f in files("valid", "head.pose")) {
            val raw = HudJson.parseToJsonElement(f.readText())
            same(raw, HudJson.encodeToJsonElement(HeadPose.serializer(), HudJson.decodeFromJsonElement(HeadPose.serializer(), raw)))
                ?.let { fail("${f.name}: $it") }
        }
    }

    @Test fun helloMatchesFixtureShape() {
        val fixture = HudJson.parseToJsonElement(File(fx, "valid/sys.hello/fake.json").readText()).jsonObject
        val mine = clientHello("emulator", "t", "emulator-desktop")
        assertEquals(fixture.keys.filterNot { it.startsWith("_") }.toSet(), mine.keys)
    }

    @Test fun geoMatchesPythonReference() {
        // Values from edith_common.geo (clock_from_bearing / range_label).
        assertEquals("2 o'clock", HudGeo.clockFromBearing(62.0))
        assertEquals("12 o'clock", HudGeo.clockFromBearing(-14.9))
        assertEquals("11 o'clock", HudGeo.clockFromBearing(14.3 - 41.5))
        assertEquals("~350 m", HudGeo.rangeLabel(325.0, 14.0))
        assertEquals("~50 m", HudGeo.rangeLabel(3.0))
        assertEquals("~150 m", HudGeo.rangeLabel(120.0, 120.0))
        assertEquals("1.2 km", HudGeo.rangeLabel(1234.0))
        assertEquals("1.0 km", HudGeo.rangeLabel(990.0))
        assertEquals("PERSON · 2 o'clock · ~400 m", HudGeo.bannerRow1("PERSON", 62.0, 410.0, null, 0.0))
        assertEquals("D2 LINK", HudGeo.bannerRow1("D2 LINK", null, null, null, 10.0))
    }
}
