package edith.app

/** rayneo flavor: Mercury SDK host; `MercurySDK.init` runs in Application.onCreate (C106). */
class HudApp : edith.platform.rayneo.RayneoApplication()

typealias HudHost = edith.platform.rayneo.RayneoHostActivity

object Flavor {
    const val NAME = "rayneo"

    /** SDK temple click sound off while PTT is armed (C46); the type argument is UNVERIFIED (`click_sound_type`, -1 = leave it). */
    fun clickSound(host: HudHost, type: Int, on: Boolean) { if (type >= 0) host.setClickSound(type, on) }
}
