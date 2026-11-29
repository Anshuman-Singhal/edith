package edith.app.core

import kotlin.math.abs

fun wrap360(d: Double): Double { val r = d % 360.0; return if (r < 0) r + 360.0 else if (r >= 360.0) 0.0 else r }
fun wrap180(d: Double): Double { val r = wrap360(d + 180.0) - 180.0; return r }

data class Pose(
    val yawDeg: Double, val pitchDeg: Double, val rollDeg: Double,
    val headingDeg: Double, val headingUncDeg: Double, val source: String,
)

/**
 * Heading fusion for `head.pose` (interfaces §3; T8). The absolute rotation vector (`rv`,
 * magnetometer-referenced, noisy) corrects the smooth but drifting game rotation vector
 * (`game_rv`) through a complementary filter on the offset between them, wrap-safe at 0/360.
 * Uncertainty = the last rv accuracy plus [driftDegPerMin] × minutes since the last rv sample.
 * Declination (magnetic → true) is a provisioned constant (UNVERIFIED; the companion owns geo).
 */
class HeadingFusion(
    var tauS: Double = 4.0,
    var declinationDeg: Double = 0.0,
    var driftDegPerMin: Double = 2.0,
    var defaultRvAccDeg: Double = 10.0,
    var rvStaleMs: Long = 2000,
) {
    private var game: Double? = null
    private var gameT = 0L
    private var pitch = 0.0
    private var roll = 0.0
    private var offset: Double? = null
    private var rv: Double? = null
    private var rvT = Long.MIN_VALUE / 2
    private var rvAcc = defaultRvAccDeg
    private var lastCorrT: Long? = null

    /** Absolute heading (magnetic, degrees) from TYPE_ROTATION_VECTOR; [accDeg] from values[4] when present. */
    fun onRv(headingMagDeg: Double, accDeg: Double?, tMs: Long, pitchDeg: Double? = null, rollDeg: Double? = null) {
        val h = wrap360(headingMagDeg + declinationDeg)
        rv = h; rvT = tMs
        rvAcc = accDeg?.takeIf { it > 0 && it < 180 } ?: defaultRvAccDeg
        if (game == null) { pitchDeg?.let { pitch = it }; rollDeg?.let { roll = it } }
        val g = game ?: return
        val off = offset
        if (off == null) { offset = wrap180(h - g); lastCorrT = tMs; return }
        val dt = ((tMs - (lastCorrT ?: tMs)).coerceAtLeast(0)) / 1000.0
        lastCorrT = tMs
        val alpha = if (dt <= 0) 0.02 else dt / (tauS + dt)
        offset = wrap180(off + alpha * wrap180(h - wrap360(g + off)))
    }

    /** Relative yaw (degrees, any reference) from TYPE_GAME_ROTATION_VECTOR. */
    fun onGameRv(yawDeg: Double, pitchDeg: Double, rollDeg: Double, tMs: Long) {
        game = wrap360(yawDeg); gameT = tMs; pitch = pitchDeg; roll = rollDeg
    }

    fun pose(nowMs: Long): Pose? {
        val g = game
        val r = rv
        val rvFresh = r != null && nowMs - rvT <= rvStaleMs
        val minutesSinceRv = ((nowMs - rvT).coerceAtLeast(0)) / 60_000.0
        return when {
            g != null && offset != null -> Pose(g, pitch, roll, wrap360(g + offset!!),
                unc(rvAcc + driftDegPerMin * minutesSinceRv), if (rvFresh) "fused" else "game_rv")
            g != null -> Pose(g, pitch, roll, g, 180.0, "game_rv")   // no absolute reference yet
            r != null -> Pose(r, pitch, roll, r, unc(rvAcc + driftDegPerMin * minutesSinceRv), "rv")
            else -> null
        }
    }

    private fun unc(x: Double) = x.coerceIn(0.0, 180.0)

    companion object {
        /** Mean of two headings (wrap-safe), for tests and smoothing. */
        fun circularMean(a: Double, b: Double): Double = wrap360(a + wrap180(b - a) / 2)
        fun angDist(a: Double, b: Double): Double = abs(wrap180(a - b))
    }
}
