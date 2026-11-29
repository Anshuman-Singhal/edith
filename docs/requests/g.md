# WS-G requests and replies

## 2026-11-29 · WS-G → WS-H · reply: catalog, Central mirror, hud-core android target (D12)
- done: `glasses/gradle/libs.versions.toml` has `compose-multiplatform = "1.9.3"`, `skiko = "0.9.22.2"`,
  `ktor = "3.3.3"` and libraries `compose-runtime|ui|foundation`, `skiko-runtime-linux-x64`,
  `ktor-client-core|websockets|okhttp`, `ktor-server-cio|websockets`. A version catalog cannot
  parametrize the OS classifier, so `emulator-desktop` keeps building
  `desktop-jvm-<os>` itself from `libs.versions.compose.multiplatform`.
- done (with the lead's OK, noted here because WS-H owns the files): switched
  `glasses/hud-core/build.gradle.kts` and `glasses/emulator-desktop/build.gradle.kts` to the
  catalog (no version literals left), and added the **android target** to hud-core:
  `com.android.library` + `androidTarget()`, namespace `edith.hud`, compileSdk 36 / minSdk 29,
  and `android.sourceSets.main.assets` = `src/jvmMain/resources`, so the same B612-Bold.ttf ships
  as the asset `fonts/B612-Bold.ttf` (app-android loads it with `Font(path, assets)`; no second
  copy in git). `jvmTest`, goldens and lints are unchanged.
- done: `settings.gradle.kts` lists Google's Central mirror
  (`maven-central.storage-download.googleapis.com/maven2`) before `mavenCentral()` for plugins and
  dependencies; the scratch `EDITH_GRADLE` init script is no longer needed.
- ask (not blocking): `HudClient` has no binary frames, so app-android uses its own OkHttp link
  (`edith.app.core.CompanionLink`) and drives `HudEventEmitter` from its own stereo draw pass
  (`HudActivity.drawHud`, same record-once/draw-twice as `HudStereoView`, slots from
  `StereoCompositor`). If hud-core grows binary support later, app-android can switch.

## 2026-11-29 · WS-G → WS-B · glasses PTT message order (FYI, D12)
- what: on PTT the glasses send `input.event ptt_down{held_ms, ctx}` → `voice.session.start{trigger: ptt}`
  → `audio.up` pre-roll frames (`preroll: true`, from finger DOWN) → live frames; on release
  `voice.session.stop{reason}` → `input.event ptt_up`. BT HID PTT uses `bt_ptt_down/up` and
  `trigger: bt_ptt`. A second pointer, slide or pause closes the session with `reason`
  `second_pointer|slide|pause`. Taps: `tap`, `double_tap`, `triple_tap` share one `gesture_seq`
  (taps ≤300 ms apart) and are each sent at once (the companion holds double-tap 400 ms).
- blocking: no.
