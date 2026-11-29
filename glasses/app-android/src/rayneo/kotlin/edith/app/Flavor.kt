package edith.app

/** rayneo flavor: Mercury SDK host; `MercurySDK.init` runs in Application.onCreate (C106). */
class HudApp : edith.platform.rayneo.RayneoApplication()

typealias HudHost = edith.platform.rayneo.RayneoHostActivity

object Flavor {
    const val NAME = "rayneo"

    /**
     * The Mercury SDK's own tap/slide threshold: `TouchDispatcherX3.IGNORE_DELTA` = 15 px in
     * mercury-sdk 0.2.6 (javap of the AAR; the council's 50 px was not this SDK). Raw slop is
     * max(system touch slop, this) unless `touch_slop_px` is provisioned (GLS-10; T6 replay tunes it).
     */
    const val SDK_SLOP_PX = 15f

    /** The X3 temple pad reports X only [council r1 §1.2]: slide_up/down come from the vendor classifier (`slide_axes=auto`). */
    const val X_ONLY_PAD = true

    /** SDK temple click sound off while PTT is armed (C46); the type argument is UNVERIFIED (`click_sound_type`, -1 = leave it). */
    fun clickSound(host: HudHost, type: Int, on: Boolean) { if (type >= 0) host.setClickSound(type, on) }
}
