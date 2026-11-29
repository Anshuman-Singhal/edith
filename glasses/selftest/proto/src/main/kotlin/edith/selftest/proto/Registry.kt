package edith.selftest.proto

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

/** One bring-up test from docs/bringup/registry/registry.json (generated from TESTS.md). */
data class RegistryTest(
    val id: String, val name: String, val tier: String, val tags: List<String>, val owners: List<String>,
    val runner: String, val procedure: String, val pass: String, val implemented: Boolean,
    val checks: List<String> = emptyList(),
)

/** A TESTS.md §Additions item (voice B1–B6, BT, LUM, LEAK). */
data class RegistryAddition(val id: String, val name: String, val owners: List<String>, val procedure: String, val pass: String, val runsIn: String)

object Registry {
    private fun s(o: JsonObject, k: String) = (o[k] as? JsonPrimitive)?.contentOrNull ?: ""
    private fun l(o: JsonObject, k: String) = (o[k] as? JsonArray)?.map { (it as JsonPrimitive).content } ?: emptyList()

    fun parse(text: String): List<RegistryTest> {
        val tests = J.parse(text)["tests"] as JsonArray
        return tests.map { el ->
            val o = el as JsonObject
            RegistryTest(
                id = s(o, "id"), name = s(o, "name"), tier = s(o, "tier"), tags = l(o, "tags"), owners = l(o, "owners"),
                runner = s(o, "runner"), procedure = s(o, "procedure"), pass = s(o, "pass"),
                implemented = (o["implemented"] as JsonPrimitive).content.toBoolean(), checks = l(o, "checks"),
            )
        }
    }

    fun additions(text: String): List<RegistryAddition> =
        ((J.parse(text)["additions"] as? JsonArray) ?: JsonArray(emptyList())).map { el ->
            val o = el as JsonObject
            RegistryAddition(s(o, "id"), s(o, "name"), l(o, "owners"), s(o, "procedure"), s(o, "pass"), s(o, "runs_in"))
        }
}
