package edith.hud

import kotlin.math.ceil
import kotlin.math.floor
import kotlin.math.max

// Ports of edith_common.geo (clock_from_bearing, round_range_m, range_label) so banner row 1 is
// composed on the glasses with the live heading (interfaces §4, C65, C102).
object HudGeo {
    fun wrap360(d: Double): Double {
        var r = d % 360.0
        if (r < 0) r += 360.0
        return if (r >= 360.0) 0.0 else r
    }

    fun wrap180(d: Double): Double = wrap360(d + 180.0) - 180.0

    fun clockHour(relDeg: Double): Int {
        val h = floor(wrap360(relDeg) / 30.0 + 0.5).toInt() % 12
        return if (h == 0) 12 else h
    }

    fun clockFromBearing(relDeg: Double): String = "${clockHour(relDeg)} o'clock"

    private fun stepM(ceM: Double?): Int {
        val ce = max(0.0, ceM ?: 0.0)
        return 50 * max(1, ceil(max(50.0, ce) / 50.0 - 1e-9).toInt())
    }

    fun roundRangeM(rangeM: Double, ceM: Double? = null): Int {
        val step = stepM(ceM)
        val r = max(0.0, rangeM)
        return max(step, floor(r / step + 0.5).toInt() * step)
    }

    fun rangeLabel(rangeM: Double, ceM: Double? = null): String {
        val r = roundRangeM(rangeM, ceM)
        if (r < 1000) return "~$r m"
        val step = 100 * ceil(stepM(ceM) / 100.0).toInt()
        val m = max(1000, floor(max(0.0, rangeM) / step + 0.5).toInt() * step)
        return "${m / 1000}.${(m % 1000) / 100} km"
    }

    /** Banner row 1: `label · <clock> · ~<range>`; label only for kinds with no bearing (C102). */
    fun bannerRow1(label: String, bearingDeg: Double?, rangeM: Double?, ceM: Double?, liveHeadingDeg: Double): String {
        if (bearingDeg == null) return label
        val clock = clockFromBearing(bearingDeg - liveHeadingDeg)
        return if (rangeM == null) "$label · $clock" else "$label · $clock · ${rangeLabel(rangeM, ceM)}"
    }
}
