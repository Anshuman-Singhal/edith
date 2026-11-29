package edith.selftest.proto

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/** D13b: pure logic behind T8, T10, T18 and B6 (no Android, no peer). */
class BenchMathTest {
    private val root = File(System.getProperty("edith.repoRoot") ?: "../..")

    @Test fun headingWrapErrorDrift() {
        assertEquals(-10.0, Heading.error(350.0, 0.0), 1e-9)
        assertEquals(10.0, Heading.error(5.0, 355.0), 1e-9)
        assertEquals(8.0, Heading.drift(listOf(358.0, 1.0, 6.0, 355.0))!!, 1e-9)
        assertEquals(0.0, Heading.circularMean(listOf(350.0, 10.0))!!.let { Heading.wrap180(it) }, 1e-9)
        assertNull(Heading.drift(emptyList()))
    }

    @Test fun fpsWindowsSkipWarmupAndReportMinimum() {
        // 30 fps for 12 s, then 8 fps for 11 s.
        val t = (0 until 360).map { it * 1000L / 30 } + (0 until 88).map { 12_000L + it * 125L }
        val w = Fps.windows(t, 10_000, 2_000)
        assertEquals(2, w.size)
        assertEquals(30.0, w[0], 0.2)
        assertTrue(w[1] < 10.0)
    }

    @Test fun currentNowUnitsSignAndPeriod() {
        // µA, negative while discharging, value updates every 1000 ms (sampled every 50 ms).
        val s = (0 until 200).map { i -> CurrentNow.Sample(i * 50L, -300_000L - (i * 50L / 1000) * 1000, "discharging", 3800) }
        val a = CurrentNow.analyze(s)
        assertEquals("uA", a["units_inferred"]); assertEquals(1, a["to_ua_scale"])
        assertEquals("negative", a["sign_discharging"]); assertEquals(1000.0, a["update_period_ms_p50"] as Double, 1e-9)
        assertEquals(true, a["readable"])
        val ma = CurrentNow.analyze(listOf(CurrentNow.Sample(0, 350, "discharging", 3800), CurrentNow.Sample(50, 360, "discharging", 3800)))
        assertEquals("mA", ma["units_inferred"]); assertEquals("positive", ma["sign_discharging"])
        // 100 mA more at 3.8 V for 20 ms = 0.38 W × 20 ms = 7.6 mJ
        assertEquals(7.6, CurrentNow.energyMj(-300_000.0, -400_000.0, 3800.0, 1, 20.0)!!, 1e-9)
        assertNull(CurrentNow.energyMj(null, 1.0, 1.0, 1, 1.0))
    }

    @Test fun syntheticModelIsDeterministicAndSized() {
        val m = SyntheticModel(64)
        val a = m.run(m.input()); val b = SyntheticModel(64).let { it.run(it.input()) }
        assertEquals(a, b, 0f)
        assertTrue(a.isFinite())
        assertTrue(SyntheticModel(160).macs in 8_000_000L..10_000_000L)
        val luma = ByteArray(320 * 240) { (it % 251).toByte() }
        assertEquals(3 * 64 * 64, m.fromLuma(luma, 320, 240, 320).size)
    }

    @Test fun b6PromptsAndRegistryChecksParse() {
        val p = B6Prompts.parse(File(root, "docs/bringup/registry/b6_commands.json").readText())
        assertEquals(100, p.size)
        assertEquals((1..100).toList(), p.map { it.n })
        assertTrue(B6Prompts.card(p).startsWith(p[0].text))
        val reg = File(root, "docs/bringup/registry/registry.json").readText()
        val t = Registry.parse(reg)
        assertTrue(t.first { it.id == "T5" }.checks.any { "Circle-aspect" in it })
        assertEquals(listOf("B1", "B2", "B3", "B4", "B5", "B6", "BT", "LUM", "LEAK"), Registry.additions(reg).map { it.id })
        assertTrue(t.all { it.implemented })
    }
}
