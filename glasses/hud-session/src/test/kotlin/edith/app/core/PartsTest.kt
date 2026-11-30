package edith.app.core

import edith.hud.HudGeo.wrap180
import edith.hud.Slot
import edith.hud.HudGeo.wrap360
import edith.platform.PowerSample
import edith.platform.StereoLayout
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class CompositorTest {
    private val c = StereoCompositor()

    @Test fun sbs1280x480HasTwoUnscaledSlots() {
        val k = c.compose(1280, 480)
        assertEquals(StereoLayout.Mode.SBS, k.mode)
        assertEquals(listOf(Slot(0f, 0f, 1f, 640, 480), Slot(640f, 0f, 1f, 640, 480)), k.slots)
        val shifted = c.compose(1280, 480, dx = 3f)
        assertEquals(3f, shifted.slots[0].x); assertEquals(637f, shifted.slots[1].x)
    }

    @Test fun mono640x480IsOneSlot() {
        val k = c.compose(640, 480)
        assertEquals(StereoLayout.Mode.MONO, k.mode)
        assertEquals(listOf(Slot(0f, 0f, 1f, 640, 480)), k.slots)
        assertEquals(0f, c.compose(640, 480, dx = 5f).slots[0].x)          // dx only applies to two eyes
    }

    @Test fun phoneWindowIsMonoScaledToFitAndCentred() {
        val k = c.compose(2400, 1080)                                       // 20:9 phone, landscape
        assertEquals(StereoLayout.Mode.MONO, k.mode)
        val s = k.slots.single()
        assertEquals(2.25f, s.scale, 1e-6f)
        assertEquals(480f, s.x, 1e-3f); assertEquals(0f, s.y, 1e-3f)
        val forced = c.compose(2400, 1080, StereoLayout.Mode.SBS)          // intent extra eyes=sbs
        assertEquals(2, forced.slots.size)
        assertEquals(1200, forced.eyeW)
        assertEquals(1200f / 640f, forced.slots[0].scale, 1e-6f)
        assertEquals(StereoLayout.Mode.MONO, c.compose(1280, 480, StereoLayout.Mode.MONO).mode)
        assertEquals(StereoLayout.Mode.SBS, StereoCompositor.parseMode("SBS"))
        assertNull(StereoCompositor.parseMode("auto"))
    }
}

private fun circularMean(a: Double, b: Double): Double = wrap360(a + wrap180(b - a) / 2)
private fun angDist(a: Double, b: Double): Double = kotlin.math.abs(wrap180(a - b))

class HeadingFusionTest {
    @Test fun wrapsAcrossNorth() {
        assertEquals(350.0, wrap360(-10.0), 1e-9); assertEquals(0.0, wrap360(360.0), 1e-9)
        assertEquals(-10.0, wrap180(350.0), 1e-9); assertEquals(10.0, wrap180(370.0), 1e-9)
        assertEquals(0.0, angDist(circularMean(350.0, 10.0), 0.0), 1e-9)
        val f = HeadingFusion(tauS = 1.0)
        var t = 0L
        repeat(200) { i ->                                                   // head turning through north
            t += 20
            val truth = wrap360(350.0 + i * 0.1)
            f.onGameRv(wrap360(truth - 123.0), 0.0, 0.0, t)                   // game frame is arbitrary
            f.onRv(truth, 5.0, t)
            val p = f.pose(t)!!
            assertTrue(p.headingDeg >= 0 && p.headingDeg < 360)
        }
        val p = f.pose(t)!!
        assertTrue("fused ${p.headingDeg} near ${wrap360(350.0 + 19.9)}", angDist(p.headingDeg, 9.9) < 1.0)
        assertEquals("fused", p.source)
    }

    @Test fun rvCorrectsGameDriftAndUncertaintyGrowsWithoutRv() {
        val f = HeadingFusion(tauS = 2.0, driftDegPerMin = 2.0)
        var t = 0L
        for (i in 0 until 3000) {                                            // 60 s; game drifts 0.5°/s, rv steady at 90
            t += 20
            f.onGameRv(wrap360(10.0 + 0.5 * t / 1000.0), 0.0, 0.0, t)
            f.onRv(90.0, 4.0, t)
        }
        val p = f.pose(t)!!
        assertTrue("drift corrected: ${p.headingDeg}", angDist(p.headingDeg, 90.0) < 1.5)
        assertEquals(4.0, p.headingUncDeg, 0.1)
        for (i in 0 until 150) { t += 20; f.onGameRv(wrap360(10.0 + 0.5 * t / 1000.0), 0.0, 0.0, t) }   // rv lost 3 s
        val q = f.pose(t + 60_000)!!                                         // a minute later
        assertEquals("game_rv", q.source)
        assertTrue(q.headingUncDeg > 5.9)
        val onlyGame = HeadingFusion().apply { onGameRv(42.0, 0.0, 0.0, 0) }.pose(0)!!
        assertEquals(180.0, onlyGame.headingUncDeg, 0.0)                     // no absolute reference
        val onlyRv = HeadingFusion(declinationDeg = -3.0).apply { onRv(1.0, null, 0) }.pose(0)!!
        assertEquals(358.0, onlyRv.headingDeg, 1e-9); assertEquals("rv", onlyRv.source)
    }
}

class LatestFrameQueueTest {
    @Test fun keepsOnlyTheNewest() {
        val q = LatestFrameQueue<Int>()
        assertNull(q.take(0))
        q.offer(1); q.offer(2); q.offer(3)
        assertEquals(3, q.take(0)); assertNull(q.take(0))
        assertEquals(2L, q.dropped); assertEquals(3L, q.offered)
        val t = Thread { Thread.sleep(50); q.offer(9) }.apply { start() }
        assertEquals(9, q.take(2000)); t.join()
        assertNull(q.take(10))
    }

    @Test fun sessionQueuesVideoDownFramesLatestOnly() {
        val s = session()
        for (i in 1..3) s.onBinary(BinFrame.pack(buildJsonObject { put("stream", "video.down/drone1"); put("seq", i); put("ts_ms", 1); put("codec", "jpeg") }, byteArrayOf(i.toByte())))
        s.onBinary(BinFrame.pack(buildJsonObject { put("stream", "audio.down"); put("seq", 1); put("ts_ms", 1); put("codec", "pcm_s16le") }, byteArrayOf()))
        val (h, p) = s.inset.take(0)!!
        assertEquals(3, p[0].toInt()); assertEquals("video.down/drone1", h["stream"]!!.jsonPrimitive.content)
        assertNull(s.inset.take(0))
    }
}

class WireTest {
    @Test fun binFrameRoundTrip() {
        val h = buildJsonObject { put("stream", "audio.up"); put("seq", 7) }
        val (h2, p) = BinFrame.unpack(BinFrame.pack(h, byteArrayOf(1, 2, 3)))
        assertEquals(h, h2); assertEquals(listOf<Byte>(1, 2, 3), p.toList())
    }

    @Test fun telemetryHasEveryRequiredFieldAndNullHeadroom() {
        val p = PowerSample(0, 87, "discharging", "usb", 31.5, 3900, -250_000, null, null, null, "MODERATE", Float.NaN)
        val b = Wire.telemetry(p, 19.5, 12.0, 8.0)
        for (k in listOf("battery_pct", "current_ua", "voltage_mv", "temp_c", "thermal_status", "thermal_headroom", "fps", "decode_ms_p95", "rtt_ms", "usb_connected"))
            assertTrue(k, k in b)
        assertEquals(JsonNull, b["thermal_headroom"])
        assertEquals(2, b["thermal_status"]!!.jsonPrimitive.content.toInt())
        assertEquals("true", b["usb_connected"]!!.jsonPrimitive.content)
        assertTrue("thermal_headroom" in Wire.telemetry(null, 0.0, 0.0, null))
    }

    @Test fun helloCarriesTokenAndMeasuredDisplay() {
        val cfg = AppConfig(ws = "ws://h:7400/v1/ws", token = "sekrit", ptt = PttMode.TOGGLE, templeConfirm = false)
        val h = Wire.hello(cfg, Wire.Device("RayNeo X3", "fp", 31), StereoCompositor().compose(2400, 1080))
        assertEquals("glasses", h["role"]!!.jsonPrimitive.content)
        assertEquals("sekrit", h["token"]!!.jsonPrimitive.content)
        assertEquals("""{"win_w":2400,"win_h":1080,"eye_w":2400,"eye_h":1080,"eyes":"mono"}""", h["display"].toString())
        assertEquals("""{"ptt":"toggle","temple_confirm":false}""", h["input"].toString())
    }

    /** The emulator and the APK send the same hello (S1); its keys match the D1 fixture. */
    @Test fun helloMatchesFixtureShape() {
        val root = java.io.File(System.getProperty("edith.repoRoot") ?: "../..")
        val fixture = kotlinx.serialization.json.Json.parseToJsonElement(
            java.io.File(root, "schemas/fixtures/valid/sys.hello/fake.json").readText()).jsonObject
        val mine = Wire.hello(AppConfig(), Wire.Device("emulator-desktop", "edith/emulator", 0, role = "emulator"), null)
        assertEquals(fixture.keys.filterNot { it.startsWith("_") }.toSet(), mine.keys)
        assertEquals("emulator", mine["role"]!!.jsonPrimitive.content)
    }
}

class AppConfigTest {
    @Test fun extrasMergeOverStoredAndRoundTrip() {
        val stored = AppConfig(ws = "ws://a:7400/v1/ws", token = "old", fps = 15).toMap()
        val c = AppConfig.merge(stored, mapOf("token" to "new", "eyes" to "SBS", "bt_keys" to "66, 62", "dx" to "2.5", "bogus" to "x"))
        assertEquals("ws://a:7400/v1/ws", c.ws); assertEquals("new", c.token); assertEquals("sbs", c.eyes)
        assertEquals(setOf(66, 62), c.btKeys); assertEquals(2.5f, c.dx); assertEquals(15, c.fps)
        assertEquals(c, AppConfig.fromMap(c.toMap()))
        assertEquals("***", c.redacted()["token"])
        assertEquals(30, AppConfig.fromMap(mapOf("fps" to "60")).fps)            // vendor ≤30 fps
        assertEquals("", AppConfig.merge(stored, mapOf("reset" to "true")).ws)
        assertTrue(c.provisioned)
    }

    /** R2-2: only the keys given are stored, so a default retuned later reaches every provisioned device; `k=` drops one. */
    @Test fun provisioningStoresOnlyTheGivenKeys() {
        val ws = "ws://a:7400/v1/ws"
        val s1 = AppConfig.provision(emptyMap(), mapOf("ws" to ws, "token" to "t", "bogus" to "x"))
        assertEquals(mapOf("ws" to ws, "token" to "t"), s1)
        val s2 = AppConfig.provision(s1 + ("slide_axes" to "xy"), mapOf("slide_axes" to "", "hold_ms" to "450"))
        assertEquals(mapOf("ws" to ws, "token" to "t", "hold_ms" to "450"), s2)
        assertEquals("auto", AppConfig.fromMap(s2).slideAxes)
        assertEquals(mapOf("fps" to "12"), AppConfig.provision(s2, mapOf("reset" to "true", "fps" to "12")))
        // an empty value is the default for every key, audio_source_record included (`none` turns it off)
        assertEquals(AppConfig(), AppConfig.fromMap(AppConfig.KEYS.associateWith { "" }))
        assertEquals("none", AppConfig.fromMap(mapOf("audio_source_record" to "none")).audioSourceRecord)
    }

    /** R2-2, GLS-16: an APK before prefs schema 2 froze every default (temple_confirm=true too); the migration drops them. */
    @Test fun schema1PrefsDropFrozenDefaultsAndTempleConfirm() {
        val ws = "ws://a:7400/v1/ws"
        val v0 = mapOf("ws" to ws, "token" to "t", "eyes" to "auto", "dx" to "0.0", "ptt" to "hold", "temple_confirm" to "true",
            "input_source" to "auto", "slide_invert" to "false", "touch_slop_px" to "", "bt_keys" to "79,85,126,127,139",
            "mic_source" to "VOICE_RECOGNITION", "audio_source_record" to "voice_recognition", "declination_deg" to "0.0",
            "pose_remap" to "ar", "fps" to "20", "two_finger_min_ms" to "250", "hold_ms" to "450", "tap_gap_ms" to "300",
            "src" to "glasses-01", "click_sound_type" to "-1")                    // what the first APK wrote
        assertEquals(mapOf("ws" to ws, "token" to "t", "hold_ms" to "450"), AppConfig.migrate(v0, from = 1))
        val v1 = AppConfig(ws = ws, token = "t", slideAxes = "xy").toMap()        // the round-1 APK (temple_confirm=false)
        assertEquals(mapOf("ws" to ws, "token" to "t", "slide_axes" to "xy"), AppConfig.migrate(v1, from = 1))
        assertEquals(v1, AppConfig.migrate(v1, from = AppConfig.PREFS_SCHEMA))  // already current: untouched
    }

    /** GLS-16: the hello never advertises temple confirm until provisioning says so (after T7). */
    @Test fun templeConfirmIsOffByDefault() {
        assertFalse(AppConfig().templeConfirm)
        val h = Wire.hello(AppConfig(), Wire.Device("x", "fp", 31), null)
        assertEquals("false", h["input"]!!.jsonObject["temple_confirm"]!!.jsonPrimitive.content)
        assertTrue(AppConfig.fromMap(mapOf("temple_confirm" to "true")).templeConfirm)
    }

    /** GLS-10: every device guess has an override; device defaults (SDK slop, X-only pad) apply unless overridden. */
    @Test fun deviceGuessesAreOverridable() {
        val d = AppConfig()
        assertEquals(15f, d.fsm(15f, xOnlyPad = true).slopPx)
        assertFalse(d.fsm(15f, xOnlyPad = true).rawVerticalSlides)
        assertTrue(d.fsm(8f, xOnlyPad = false).rawVerticalSlides)
        val o = AppConfig.fromMap(mapOf("touch_slop_px" to "40", "slide_axes" to "xy", "pose_remap" to "-y,x",
            "key_gestures" to "true", "debug" to "1", "max_press_ms" to "6000"))
        assertEquals(40f, o.fsm(15f, true).slopPx)
        assertTrue(o.fsm(15f, true).rawVerticalSlides)
        assertEquals("-y,x", o.poseRemap)
        assertEquals("ar", AppConfig.fromMap(mapOf("pose_remap" to "x,-x")).poseRemap)   // invalid pair → default
        assertEquals(6000L, o.fsm(15f, true).maxPressMs)
        assertTrue(o.keyGestures && o.debug)
        assertEquals(o, AppConfig.fromMap(o.toMap()))
    }
}
