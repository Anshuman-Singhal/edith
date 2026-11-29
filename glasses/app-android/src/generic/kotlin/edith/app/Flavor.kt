package edith.app

/** generic flavor: any Android phone, no vendor SDK. */
class HudApp : android.app.Application()

typealias HudHost = edith.platform.generic.GenericHostActivity

object Flavor {
    const val NAME = "generic"

    /** No vendor SDK: the system touch slop alone. */
    const val SDK_SLOP_PX = 0f

    /** Phones report both axes: raw slides classify up/down too. */
    const val X_ONLY_PAD = false

    @Suppress("UNUSED_PARAMETER")
    fun clickSound(host: HudHost, type: Int, on: Boolean) {}
}
