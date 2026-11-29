# Walkthrough: glasses bring-up kit (D13), the HUD app (D12) and the shared Kotlin modules

One runnable path from a fresh clone to results, on any laptop. Steps 1–4 need no glasses.

```bash
# 1. Python env + the RayNeo SDK (vendor sample zip from the RayNeo developer docs; never committed)
uv sync
tools/fetch_rayneo_sdk.sh --from ~/Downloads/MercuryAndroidSample_v0.2.6.zip
#   → sha256 OK ×2, POM with 7 dependency groups, xr2-platform.jks absent

# 2. Build, test, aapt2-check (one Gradle build at a time; ~3 min cold)
./edith glasses test       # registry check, JVM peer tests (T9/T11/T13 vs selftest --serve), Robolectric, APK + aapt2
./edith glasses dist --selftest
cat dist/SHA256SUMS        # hand dist/ to whoever holds the glasses (INSTALL.md §3 checks the hash)

# 3. Rehearse the host side without hardware
tools/bringup.sh --dry-run --tier g0      # fake adb; writes docs/bringup/dryrun.json, schema-validated

# 4. Peer on its own (another terminal can curl it)
./edith glasses selftest --serve --token none &
curl -s localhost:7400/healthz; kill %1

# 5. With the glasses (session 1): follow docs/bringup/INSTALL.md §4–6
./edith glasses selftest --serve          # terminal 1
tools/bringup.sh --tier g0                # terminal 2: T0–T4, install, provision
#   … run T5 → T6 → T7 → T9 → T13 → T14 on the glasses (CHECKLIST.md) …
tools/bringup.sh --pull-only              # results → runs/bringup/<ts>/
```

Where things live: tests are defined in `docs/bringup/TESTS.md` (normative); `./edith glasses
registry` regenerates `registry/registry.json` (bundled into the APK) and `CHECKLIST.md`. The
peer protocol is `docs/bringup/PROTOCOL.md`. SDK-free client logic is `glasses/selftest/proto`
(`:selftest-proto`); `glasses/platform-rayneo` is the only module importing `com.ffalcon.*`.
Without the SDK, `cd glasses && ./gradlew help :platform-api:assemble` warns and succeeds, and the
`generic` selftest flavor runs on any Android phone (`:selftest:assembleGenericDebug`).

## D12: the HUD app (`glasses/app-android`)

```bash
./edith glasses test        # + app-android JVM/Robolectric tests, both HUD APKs, aapt2 + com.ffalcon dex checks
./edith glasses dist        # dist/edith-hud-{rayneo,generic}-debug.apk; keeps dist/edith-selftest-rayneo-debug.apk
cat dist/SHA256SUMS

# on the glasses: start the companion with ./edith up --demo --glasses; its REAL GLASSES box prints
# the laptop IP, this run's token and the exact adb line (companion-and-demo.md §D)
tools/bringup.sh --hud --token <companion token> [--peer-ip <laptop IP>]
#   = adb install -r -g dist/edith-hud-rayneo-debug.apk (uninstall/reinstall on a debug-key mismatch)
#   + adb shell am start -n edith.glasses/edith.app.HudActivity --es ws ws://IP:7400/v1/ws --es token T
# any phone: install dist/edith-hud-generic-debug.apk, package edith.glasses.generic
```

Every device-specific default is overridable with one more `--es key value` (persisted; see
`AppConfig.kt`): `eyes auto|sbs|mono`, `dx`, `ptt hold|toggle|bt_key`, `input_source auto|raw|sdk`,
`slide_invert`, `touch_slop_px`, `hold_ms`, `tap_gap_ms`, `bt_keys 79,85,...`, `mic_source`,
`audio_source_record <value>|none`, `declination_deg`, `pose_remap ar|none`, `fps`, `reset true`.
## Code map (`glasses/`)

| Module | What | Used by |
|---|---|---|
| `:hud-core` (KMP jvm + android) | wire models, layout, `HudRenderer`, `HudStereoView`, `Glyphs.kt`, `HudEventEmitter`, B612, lints + goldens | everything below |
| `:input-fsm` (pure JVM) | `InputFsm` (raw touches → `input.event`), FSM replay | `:hud-session`, `:selftest` (T6/T7 replay) |
| `:hud-session` (pure JVM) | `HudSession`, `CompanionLink` (the OkHttp WebSocket client), `PttAudioPipe`, `HeadingFusion`, `StereoCompositor`, `AppConfig` | `:app-android`, `:emulator-desktop` |
| `:app-android` | `HudActivity` / `AndroidParts.kt` bind the session to MotionEvent/KeyEvent, AudioRecord, rotation-vector sensors and Compose | the HUD APKs |
| `:emulator-desktop` | Compose Desktop window, `--headless`, `--replay` (`./edith hud emulator`) | `./edith up --emulator` |
| `:platform-api`, `:platform-generic`, `:platform-rayneo` | device abstraction; only `platform-rayneo` imports `com.ffalcon.*` | APKs |
| `:selftest`, `:selftest-proto` | the bring-up APK and its SDK-free client logic | session 1 |

The APK and the emulator run the same session, link and input code, so the emulator's
integration test exercises the shipped path; hud-core has no WebSocket client of its own. The
JVM tests (`./edith glasses test`) exercise everything except the Android bindings. On-device
behaviour is UNVERIFIED until session 1 (T5–T9).
