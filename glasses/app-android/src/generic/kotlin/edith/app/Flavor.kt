package edith.app

/** generic flavor: any Android phone, no vendor SDK. */
class HudApp : android.app.Application()

typealias HudHost = edith.platform.generic.GenericHostActivity

object Flavor {
    const val NAME = "generic"

    @Suppress("UNUSED_PARAMETER")
    fun clickSound(host: HudHost, type: Int, on: Boolean) {}
}
