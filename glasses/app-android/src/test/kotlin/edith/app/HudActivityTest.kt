package edith.app

import android.Manifest
import android.app.Application
import android.content.Context
import android.content.Intent
import android.os.SystemClock
import android.util.TypedValue
import android.view.MotionEvent
import androidx.test.core.app.ApplicationProvider
import edith.app.core.AppConfig
import edith.app.core.HudSession
import edith.app.core.Transport
import edith.app.core.Wire
import edith.platform.MicPort
import edith.platform.PcmStream
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

/**
 * Robolectric (sdk 31, the likely device level; C106): the activity starts with its AppCompat
 * theme under the flavor Application (rayneo: MercurySDK.init before BaseEventActivity), intent
 * extras are persisted as the connection config, and pause releases the mic and resets the RayNeo
 * voice mode (`audio_source_record=off`).
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], qualifiers = "w1280dp-h480dp-land-mdpi")
class HudActivityTest {
    private val app: Application = ApplicationProvider.getApplicationContext()

    private fun intent() = Intent(app, HudActivity::class.java)
        .putExtra("ws", "ws://127.0.0.1:9/v1/ws").putExtra("token", "tok-1").putExtra("eyes", "mono")
        .putExtra("fps", 12).putExtra("ptt", "toggle")

    @Test fun startsWithItsAppCompatTheme() {
        val a = Robolectric.buildActivity(HudActivity::class.java, intent()).setup().get()
        assertEquals(R.style.Theme_Edith_Hud, app.packageManager.getActivityInfo(a.componentName, 0).themeResource.takeIf { it != 0 }
            ?: app.applicationInfo.theme)
        val tv = TypedValue()
        assertTrue("AppCompat attrs resolve", a.theme.resolveAttribute(androidx.appcompat.R.attr.windowActionBar, tv, true))
        assertEquals("NoActionBar", 0, tv.data)
        assertTrue(a.theme.resolveAttribute(android.R.attr.windowBackground, tv, true))
        assertEquals(0xFF000000.toInt(), tv.data)
        assertEquals(Flavor.NAME, if (a is edith.platform.generic.GenericHostActivity) "generic" else "rayneo")
    }

    @Test fun intentExtrasArePersistedAsConnectionConfig() {
        val a = Robolectric.buildActivity(HudActivity::class.java, intent()).setup().get()
        assertEquals("ws://127.0.0.1:9/v1/ws", a.session.cfg.ws)
        assertEquals("tok-1", a.session.cfg.token)
        val prefs = app.getSharedPreferences(ConfigStore.PREFS, Context.MODE_PRIVATE)
        assertEquals("ws://127.0.0.1:9/v1/ws", prefs.getString("ws", null))
        assertEquals("tok-1", prefs.getString("token", null))
        assertEquals("12", prefs.getString("fps", null))               // --ei stored as a string
        assertEquals("toggle", prefs.getString("ptt", null))
        a.finish()
        // a plain launcher start (no extras) comes up with the persisted config
        val ctlB = Robolectric.buildActivity(HudActivity::class.java, Intent(app, HudActivity::class.java)).setup()
        val b = ctlB.get()
        assertEquals("tok-1", b.session.cfg.token)
        assertEquals("mono", b.session.cfg.eyes)
        assertEquals(12, b.session.cfg.fps)
        // re-provisioning through onNewIntent changes only what is given
        ctlB.newIntent(Intent(app, HudActivity::class.java).putExtra("token", "tok-2"))
        assertEquals("tok-2", b.session.cfg.token)
        assertEquals("ws://127.0.0.1:9/v1/ws", b.session.cfg.ws)
        assertEquals("tok-2", prefs.getString("token", null))
    }

    /**
     * R2-2, GLS-10, GLS-16: a device provisioned by an older APK (every default frozen into prefs,
     * temple_confirm=true) comes up with today's defaults and keeps only what was set on purpose;
     * provisioning stores only the keys given, and an empty extra (`bringup.sh --extra k=`) removes one.
     */
    @Test fun oldPrefsAreMigratedAndOnlyGivenKeysAreStored() {
        val prefs = app.getSharedPreferences(ConfigStore.PREFS, Context.MODE_PRIVATE)
        prefs.edit().apply {
            AppConfig(ws = "ws://127.0.0.1:9/v1/ws", token = "tok-0", holdMs = 450).toMap().forEach { (k, v) -> putString(k, v) }
            putString("temple_confirm", "true")
        }.commit()
        val a = Robolectric.buildActivity(HudActivity::class.java, Intent(app, HudActivity::class.java)).setup().get()
        assertFalse(a.session.cfg.templeConfirm)
        assertEquals(450L, a.session.cfg.holdMs)
        assertEquals("tok-0", a.session.cfg.token)
        assertEquals(setOf("ws", "token", "hold_ms", ConfigStore.SCHEMA_KEY), prefs.all.keys)
        a.finish()

        val ctl = Robolectric.buildActivity(HudActivity::class.java, Intent(app, HudActivity::class.java).putExtra("slide_axes", "xy")).setup()
        assertEquals("xy", prefs.getString("slide_axes", null))
        assertEquals(setOf("ws", "token", "hold_ms", "slide_axes", ConfigStore.SCHEMA_KEY), prefs.all.keys)
        ctl.newIntent(Intent(app, HudActivity::class.java).putExtra("slide_axes", ""))
        assertFalse(prefs.contains("slide_axes"))
        assertEquals("auto", ctl.get().session.cfg.slideAxes)
    }

    /** R2-3: after a failed mic open, the next BT PTT press opens the mic again and reads its own result. */
    @Test fun btPttAfterAMicFailureOpensTheMicAfresh() {
        shadowOf(app).grantPermissions(Manifest.permission.RECORD_AUDIO)
        var busy = true
        val port = object : MicPort {
            override fun sources() = listOf("MIC")
            override fun open(source: String, sampleRate: Int, channels: Int): PcmStream {
                if (busy) throw IllegalStateException("mic busy")
                return object : PcmStream {
                    override val source = source
                    override val requestedRate = sampleRate
                    override val requestedChannels = channels
                    override val actualRate = sampleRate
                    override val actualChannels = channels
                    override fun start() = 0L
                    override fun read(buf: ShortArray, off: Int, len: Int): Int { Thread.sleep(5); return 0 }
                    override fun close() {}
                }
            }
        }
        lateinit var s: HudSession
        val mic = AndroidMicControl(app, port, { s.cfg }) {}
        s = HudSession(AppConfig(ws = "ws://127.0.0.1:9/v1/ws"), SystemClock::uptimeMillis, System::currentTimeMillis, mic,
            Wire.Device("test", "fp", 31))
        val sent = mutableListOf<String>()
        s.transport = object : Transport {
            override val connected = true
            override fun sendText(s: String): Boolean { sent += s; return true }
            override fun sendBinary(b: ByteArray) = true
        }
        fun voice() = sent.filter { it.contains("\"voice.session.") }.map {
            val body = Json.parseToJsonElement(it).jsonObject["body"]!!.jsonObject
            it.substringAfter("\"type\":\"voice.session.").substringBefore('"') + (body["reason"]?.jsonPrimitive?.content?.let { r -> ":$r" } ?: "")
        }
        fun press() {
            val t = SystemClock.uptimeMillis()
            s.key(true, 79, 0, t); mic.awaitIdle(); s.tick()
            s.key(false, 79, 0, t); mic.awaitIdle()
        }
        press()                                            // another app holds the mic
        assertEquals("AudioRecord init failed: mic busy", mic.error)
        // No audio can come: refused at PttOpen if the open already failed, else started and aborted.
        assertTrue(sent.toString(), voice() in listOf(emptyList(), listOf("start", "stop:mic_error")))
        sent.clear(); busy = false
        press()
        assertEquals(null, mic.error)
        assertEquals(sent.toString(), listOf("start", "stop:key_up"), voice())
    }

    /** GLS-8: the hello's display is the measured window from the first connection on, not a guess. */
    @Test fun helloCarriesTheActivityWindowBeforeTheFirstFrame() {
        val a = Robolectric.buildActivity(HudActivity::class.java, intent().putExtra("eyes", "auto")).create().get()
        val c = a.session.composition
        assertTrue("composition measured in onCreate", c != null)
        assertEquals(1280, c!!.winW); assertEquals(480, c.winH)
        assertTrue(a.session.helloEnvelope(), a.session.helloEnvelope().contains("\"win_w\":1280"))
    }

    /** GLS-14: selftest key fallbacks (DEL/ESC = double tap, ENTER = tap) do nothing on the HUD unless key_gestures=true. */
    @Test fun keyFallbackGesturesAreIgnoredByDefault() {
        val a = Robolectric.buildActivity(HudActivity::class.java, intent()).setup().get()
        val sent = mutableListOf<String>()
        a.session.transport = object : edith.app.core.Transport {
            override val connected = true
            override fun sendText(s: String): Boolean { sent += s; return true }
            override fun sendBinary(b: ByteArray) = true
        }
        a.onGesture(edith.platform.GestureEvent(edith.platform.Gesture.DOUBLE_TAP, SystemClock.uptimeMillis(), "key", "KEYCODE_DEL"))
        assertTrue(sent.none { it.contains("double_tap") })
        a.session.reconfigure(a.session.cfg.copy(keyGestures = true))
        a.onGesture(edith.platform.GestureEvent(edith.platform.Gesture.DOUBLE_TAP, SystemClock.uptimeMillis(), "key", "KEYCODE_DEL"))
        assertTrue(sent.any { it.contains("double_tap") })
    }

    @Test fun pauseReleasesMicAndTurnsVoiceModeOff() {
        shadowOf(app).grantPermissions(Manifest.permission.RECORD_AUDIO)
        val ctl = Robolectric.buildActivity(HudActivity::class.java, intent().putExtra("ptt", "hold")).setup()
        val a = ctl.get()
        val t = SystemClock.uptimeMillis()
        a.dispatchTouchEvent(MotionEvent.obtain(t, t, MotionEvent.ACTION_DOWN, 100f, 100f, 0))   // single-pointer DOWN arms the mic
        assertTrue("mic requested on DOWN", a.mic.isOpen)
        a.mic.awaitIdle()
        assertEquals("AudioRecord work runs off the UI thread (GLS-5)", "edith-mic-ctl", a.mic.workerThread)
        assertEquals("mic opened: ${a.mic.error}", "audio_source_record=voice_recognition", a.mic.lastAudioParam)
        assertEquals("VOICE_RECOGNITION", a.mic.source)
        ctl.pause()
        assertFalse(a.mic.isOpen)
        a.mic.awaitIdle()
        assertEquals("audio_source_record=off", a.mic.lastAudioParam)
        assertFalse(a.session.fsm.pttOpen)
        ctl.stop().destroy()
    }
}
