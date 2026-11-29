package edith.selftest

import android.content.Intent
import android.os.SystemClock
import androidx.test.core.app.ApplicationProvider
import edith.platform.Gesture
import edith.platform.GestureEvent
import edith.selftest.proto.J
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * Robolectric smoke test (sdk 31, the likely device level): the activity starts with its flavor
 * Application (rayneo: MercurySDK.init before BaseEventActivity), persists provisioning, writes
 * results.json, and T5 can be driven to completion by gestures alone.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], qualifiers = "w1280dp-h480dp-land-mdpi")
class SelfTestActivityTest {
    private fun tap(a: SelfTestActivity, g: Gesture = Gesture.TAP) =
        a.onGesture(GestureEvent(g, SystemClock.uptimeMillis(), "temple_sdk", "test"))

    @Test fun startsProvisionedAndRunsT5() {
        val i = Intent(ApplicationProvider.getApplicationContext(), SelfTestActivity::class.java)
            .putExtra("peer", "ws://192.0.2.1:7400/v1/selftest").putExtra("token", "tok")
        val a = Robolectric.buildActivity(SelfTestActivity::class.java, i).setup().get()
        assertEquals("ws://192.0.2.1:7400/v1/selftest", a.peer?.wsUrl)
        assertEquals(19, a.registry.size)
        assertTrue(a.results.file.isFile)

        tap(a)                                  // intro -> T5
        assertEquals("T5", a.current.id)
        tap(a)                                  // start T5
        tap(a, Gesture.SLIDE_FORWARD)           // right-eye offset +1
        tap(a)                                  // pattern done -> questions
        repeat(4) { tap(a) }                    // 4 × yes
        val doc = J.parse(a.results.file.readText())
        val t5 = (doc["tests"] as JsonObject)["T5"] as JsonObject
        assertEquals("pass", J.str(t5, "status"))
        assertEquals(1.0, J.num(t5["metrics"] as JsonObject, "right_eye_offset_px"))
        tap(a)                                  // DONE -> next
        assertEquals("T6", a.current.id)
        tap(a, Gesture.DOUBLE_TAP)              // back
        assertEquals("T5", a.current.id)
    }

    private fun goto(a: SelfTestActivity, id: String) { a.go(a.screens.indexOfFirst { it.id == id }); assertEquals(id, a.current.id) }

    private fun draw(a: SelfTestActivity) {
        val bmp = android.graphics.Bitmap.createBitmap(1280, 480, android.graphics.Bitmap.Config.ARGB_8888)
        a.view.layout(0, 0, 1280, 480); a.view.draw(android.graphics.Canvas(bmp))
    }

    private fun status(a: SelfTestActivity, id: String): String? =
        J.str(((J.parse(a.results.file.readText())["tests"] as JsonObject)[id] as JsonObject), "status")

    /** D13b: every T5–T18 test and every addition has a screen; each renders idle; quick ones complete. */
    @Test fun d13bScreensRenderAndQuickOnesComplete() {
        val a = Robolectric.buildActivity(SelfTestActivity::class.java,
            Intent(ApplicationProvider.getApplicationContext(), SelfTestActivity::class.java)).setup().get()
        val ids = a.screens.map { it.id }
        assertEquals((5..18).map { "T$it" }.toSet() + setOf("BT", "B4", "B5", "B6", "LUM", "LEAK"), ids.filter { it != "intro" && it != "done" }.toSet())
        for (s in a.screens) { a.go(a.screens.indexOf(s)); s.intro(); s.status(); draw(a) }

        goto(a, "B5"); tap(a); assertEquals("skipped", status(a, "B5"))
        goto(a, "T12"); tap(a); assertEquals("skipped", status(a, "T12"))   // no peer

        goto(a, "T16"); tap(a); draw(a)
        repeat(20) { tap(a) }                   // part A: all readable
        repeat(3) { tap(a) }                    // part B: 3 viewers read it
        assertEquals("pass", status(a, "T16"))

        goto(a, "LEAK"); tap(a); draw(a)
        repeat(8) { tap(a) }; tap(a, Gesture.DOUBLE_TAP)   // last = white@10m not visible
        assertEquals("measured", status(a, "LEAK"))

        goto(a, "LUM"); tap(a); draw(a)
        tap(a, Gesture.DOUBLE_TAP); repeat(20) { tap(a) }
        assertEquals("measured", status(a, "LUM"))

        goto(a, "B6"); tap(a); tap(a); tap(a)  // speaker S1, indoor, then consent prompt
        assertTrue(a.current.status().first().contains("consent"))
        tap(a, Gesture.DOUBLE_TAP)              // no consent -> between sessions
        tap(a, Gesture.DOUBLE_TAP)              // finish
        assertEquals("measured", status(a, "B6"))
    }
}
