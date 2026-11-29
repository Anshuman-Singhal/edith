# Glasses bring-up tests T0–T18 (normative, PLAN v3)

Owner: WS-G (Arjun). This table is the **normative** definition of the bring-up tests (C104). It is seeded from [council/r1/platform.md §5](../council/r1/platform.md#5-day-one-bring-up-checklist) with the v2/v3 changes applied. The registry (`registry/registry.json`, shipped in the APK) and `CHECKLIST.md` are **generated from this file** by `./edith glasses registry`: the test table, the per-test checks and the additions below. Edit them here only.

- **Runners.** T0–T4 run host-side in `tools/bringup.sh`. T5–T18 run in the `:selftest` APK (`SelfTestActivity`), which needs no companion.
- **Host peer.** T9, T11, T12, T13, B4 and B6 talk to `./edith glasses selftest --serve` (aiohttp, no companion dependency, `/v1/selftest` on :7400; do not run the companion at the same time). `bringup.sh` provisions the APK with `--es peer ws://<ip>:7400/v1/selftest`.
- **Results.** Each run writes `runs/bringup/<ts>/results.json` (validated against its schema) plus the build fingerprint. `bringup.sh` pulls it.
- **Tier `g0`** marks the G0-critical tests for session 1 (Dec 10 gate): T0, T5, T6, T7, T9, T13, T14.
- **Prerequisite.** The `rayneo` flavor's `Application.onCreate` calls `MercurySDK.init` (otherwise `BaseEventActivity` throws `UninitializedPropertyAccessException`) [probed by platform r3].

| # | Tier | Owner | Test | Procedure | Pass |
|---|---|---|---|---|---|
| T0 | g0 | Arjun | Identity | `getprop` release/sdk/model/board/fingerprint; `dumpsys sensorservice` | Recorded; API 31–32 confirmed or flagged |
| T1 | — | Arjun | ADB (USB) | Settings → General → swipe left ×10 on About Device; enable App Lab; `adb devices` | Device listed |
| T2 | — | Arjun | ADB (Wi-Fi) | `adb tcpip 5555`, then `adb connect ip:5555`, then `install -r` | Works, or USB-only noted |
| T3 | — | Arjun | Install | Install the vendor sample + ours. On `INSTALL_FAILED_UPDATE_INCOMPATIBLE` (debug key from another machine), `bringup.sh` uninstalls, reinstalls and re-provisions (C106) | Both in the launcher; no crash in 5 min |
| T4 | — | Arjun | Screen mirror | `scrcpy --display 0`; if black, set multi-pass | Mirror usable for demos |
| T5 | g0 | Alisha | Binocular | `wm size`; L/R test pattern with grid and safe-area box; right-eye offset ±10 px; **circle-aspect check**; L-only and R-only glyphs | Size recorded; one fused image, no double vision; circle not squashed (else the stereo mode is wrong); corners visible; ≤5% janky frames at 30 fps (`gfxinfo`) |
| T6 | g0 | Arjun | Touch | Log raw events + `TempleAction`, 20 trials per gesture; record the system "natural mode" slide direction | ≥19/20 each; keycodes and slide direction recorded |
| T7 | g0 | Arjun | PTT | Hold right temple 1 s, left temple 1 s, two-finger hold; 5 min of normal wear and frame adjusting; log the raw event sequence of a triple-tap | Our app gets DOWN/UP (or choose toggle); **DOWN → first captured audio frame ≤100 ms**; **0** confirm-class false triggers |
| T8 | — | Arjun | Heading | List sensors; N/E/S/W vs. a phone compass after figure-8 calibration; 5 min still | Error ≤15°; drift ≤5°/5 min (target) |
| T9 | g0 | Om | Mic | 10 s in each RayNeo mode and each stock source; bystander at 1 m; 20 commands. PCM streams to `selftest --serve`, which writes WAVs to `runs/bringup/<ts>/` for offline ASR scoring | Rate and channels as requested; wearer ≥10 dB above bystander; quiet WER ≤10% (offline) |
| T10 | — | Arjun | Camera | Enumerate IDs/sizes/fps; preview 640×480 and 1280×720 for 5 min | ≥10 fps sustained at 720p; no session errors |
| T11 | — | Arjun | Wi-Fi | TCP up/down against `selftest --serve`; 2.4 vs. 5 GHz; router and hotspot | ≥10 Mbit/s each way; RTT p95 <30 ms (router) |
| T12 | — | Arjun | WS soak | Selftest: 30 min WS soak to `selftest --serve` (1 Hz pings), then the peer drops the link and refuses it for 5 s (a simulated companion kill). Full app: 30 min with `./edith up`, then kill the companion | Reconnect <3 s; HUD shows staleness |
| T13 | g0 | Arjun | Inset | `selftest --serve` sends 320×240 JPEG at 15 fps with `frame_id`; the glasses echo `{frame_id, recv→decoded ms}`. Latency is RTT-based, so no clocks are compared. List H.264 codecs | Latency p95 ≤150 ms, drops <2%, decode p95 <10 ms |
| T14 | g0 | Arjun | Battery | 100→20% at full load (HUD + mic + inset + camera at 10 fps) and HUD-only; log every 10 s; also try while charging | Full load ≥30 min, HUD-only ≥60 min (targets); `CURRENT_NOW` readable |
| T15 | — | Arjun | Thermals | Same runs plus thermal status, headroom, IR temperature | No `MODERATE` within 20 min of HUD + audio; camera onset time recorded |
| T16 | — | Alisha | Daylight | In sun: brightness 50–200, fonts 16–32, swatches `fg` / `friend` / `#FFD400` / `#FF3030`; 3 viewers | Banner read in <1 s by 3/3; no reboot |
| T17 | — | Arjun | Wear/sleep | Remove, replace, idle 10 min | Behaviour documented; clean resume |
| T18 | — | Arjun, Anshuman | Inference | `benchmark_model` CPU/GPU/NNAPI/QNN on YOLOX-Nano fp32/fp16/int8 (`bringup.sh --tier all`, once the model is fetched); in the APK: camera → frame timing, a synthetic CPU reference workload with the energy harness, and `CURRENT_NOW` sign, units and update period | p50/p95 ms, mJ/inference, thermal status, `CURRENT_NOW` semantics recorded |

## Checks (normative)

One checklist line per check; the threshold is in bold. The generator attaches each line to its test.

- **T5** Circle-aspect: the fused circle is round (a squashed circle means the stereo mode is wrong); operator answer `circle_round` = **yes**
- **T5** L-only glyph only in the left eye, R-only only in the right; all 4 corner marks visible; right-eye offset recorded (**±10 px** max)
- **T5** Janky frames **≤5%** at 30 fps (APK FrameMetrics and `bringup.sh` `gfxinfo`)
- **T6** Each gesture **≥19/20**; keycodes and the "natural mode" slide direction recorded (`t6_raw.jsonl`)
- **T6** The HUD's InputFsm replay of each prompt's raw touches recorded per slop (`per_gesture[].fsm`, GLS-11); informational, it picks `touch_slop_px`
- **T7** Raw triple-tap event sequence logged: **3** triple-taps in `t7_raw.jsonl` (step `triple_tap`)
- **T7** DOWN → first captured audio frame p95 **≤100 ms** (cold path; TESTS.md definition)
- **T7** **0** confirm-class false triggers in 5 min of normal wear
- **T7** The HUD's InputFsm replay per step recorded (`fsm_per_step`): holds → `ptt_down`; wear → no `two_finger_hold` / `triple_tap` (informational)
- **T8** N/E/S/W error **≤15°** each vs. a phone compass after figure-8; drift **≤5°** in 5 min still
- **T9** Rate and channels as requested; wearer − bystander **≥10 dB**; quiet WER **≤10%** (offline, `./edith glasses score-voice`)
- **T10** 720p: every 10 s window **≥10 fps** for 5 min; **0** camera session errors; 640×480 recorded
- **T11** Down and up **≥10 Mbit/s**; RTT p95 **<30 ms** (router); band and router/hotspot written down
- **T12** Reconnect after the peer returns **<3 s** (peer-measured); STALE shown during the outage = **yes**
- **T13** Latency p95 **≤150 ms**; drops **<2%**; decode p95 **<10 ms**; H.264 decoders listed
- **T14** Full load **≥30 min**, HUD-only **≥60 min** (100→20%, targets); `CURRENT_NOW` readable
- **T15** No `MODERATE` within **20 min** of HUD + audio; camera thermal onset time recorded; IR temperature of the temple written down
- **T16** Swatches `fg` `#E8FFE8` / `friend` `#33DDFF` / `#FFD400` / `#FF3030` at brightness 50–200 and fonts 16–32 px; banner read in **<1 s** by **3/3** viewers; no reboot
- **T17** Remove / replace / idle 10 min: lifecycle and screen events logged; clean resume (**no** crash, **no** ANR, peer link back)
- **T18** `CURRENT_NOW` sign (discharging), units (µA vs. mA) and update period (ms) recorded; p50/p95 ms and mJ/inference per workload; thermal status before/after

## Additions (normative)

Session items beyond T0–T18 (PLAN D13b): voice B1–B6 ([council/r1/voice.md](../council/r1/voice.md) §3), HUD luminance and forward leakage ([council/r1/hud.md](../council/r1/hud.md)), and the BT HID PTT key (C46, C72). The APK writes them into `results.json` under their own ids.

| ID | Owner | Item | Procedure | Pass | Runs in |
|---|---|---|---|---|---|
| B1 | Om, Arjun | Input log | Log every temple, ring and BT event raw: T6, T7 and BT write `t6_raw.jsonl`, `t7_raw.jsonl`, `bt_raw.jsonl` | Every gesture class and key seen has its raw sequence logged | selftest APK (T6, T7, BT) |
| B2 | Om | Mic modes | T9: 10 s in each RayNeo mode and stock source; compare `VOICE_RECOGNITION` with `UNPROCESSED` for hidden NS/AGC | Rate/channels, wearer − bystander and level per source recorded; NS/AGC noted | selftest APK (T9) + peer WAVs |
| B3 | Om, Arjun | Frame round trip | T13: RTT p50/p95 and jitter to the peer | RTT and jitter recorded (T13 thresholds apply) | selftest APK (T13) |
| B4 | Om | TTS and speaker bleed | List `TextToSpeech` engines; speak a read-back phrase while recording `VOICE_RECOGNITION`, then the same time in silence; both WAVs go to the peer | Engines listed; bleed (dB over silence) recorded | selftest APK (B4) |
| B5 | Om, Anshuman | On-glasses ASR RTF | sherpa-onnx Moonshine-Tiny / zipformer RTF and battery drain on the glasses | APK: SKIPPED until an on-device ASR runtime ships (P1); laptop RTF over the B6 WAVs recorded by `./edith glasses score-voice` | laptop (score-voice) |
| B6 | Om | Real command set | Each consenting team member reads 100 grammar commands, one prompt at a time (TAP = next, 2×TAP = redo), indoors and outdoors in wind; one WAV per command plus its expected text streams to the peer | ≥100 WAVs per speaker and environment with consent recorded; WER and intent accuracy from `./edith glasses score-voice` | selftest APK (B6) + laptop |
| BT | Arjun | BT HID PTT key | Pair the BT HID button; hold it 1 s, 5 times; log KeyEvents (keycode, device, DOWN/UP, repeats) and DOWN → first audio frame | **5/5** DOWN+UP delivered; keycode recorded; DOWN → first audio frame p95 **≤100 ms** | selftest APK (BT) |
| LUM | Alisha | HUD luminance | Patterns `fg`, night `#33FF66`, white and a HUD-like frame at brightness 1/50/100/200/255; read a luminance meter at the eyebox; the wearer marks the minimum readable level | Min/max luminance (cd/m²) recorded per pattern; night <5 cd/m² (target) | selftest APK (LUM) + meter |
| LEAK | Alisha | Forward light leakage | Dark room; the wearer shows night, HUD-like and full-white patterns at max brightness; an observer 1, 5 and 10 m in front answers visible yes/no; one photo at fixed exposure per step | Visibility per pattern × distance recorded; night pattern not visible at 10 m (target) | selftest APK (LEAK) |

## Definitions (normative; R4 platform nits)

- **T13 latency.** The peer stamps each frame's send time `t_send` on its own monotonic clock. The glasses decode the frame and then echo `{frame_id, recv_to_decoded_ms = d}`, and the peer stamps the echo's arrival `t_echo`. So `RTT = t_echo − t_send` (peer clock only; no clocks are compared, and RTT includes `d`). The one-way latency estimate is **`L = (RTT − d)/2 + d`**: half the network round trip plus the decode time. "Latency p95 ≤150 ms" bounds p95(L). Both raw RTT and `d` are logged per frame in `runs/bringup/<ts>/t13.jsonl`. A frame is **dropped** if no echo for it reaches the peer within 2 s after the last frame was sent. "Decode p95" is p95(d).
- **T7 DOWN → first captured audio frame.** From the touch `ACTION_DOWN` event time (`MotionEvent.getEventTime`, uptime ms) to the return of the first `AudioRecord.read` (20 ms chunk) after `startRecording()` on a pre-constructed recorder. This is the cold path; the D12 app keeps a pre-roll ring, which is faster.
- **T6 trials.** For each prompted gesture the operator performs 20 attempts. The APK counts every gesture the platform classifies; a hit is a classified gesture equal to the prompt. Pass is hits ≥ 19 of the 20 attempts. The raw `MotionEvent`/`KeyEvent` streams are logged alongside.
- **T9 levels.** `wearer_minus_bystander_db` = RMS dBFS of the `wearer` segment minus RMS dBFS of the `bystander` segment, both on `VOICE_RECOGNITION`.
- **Results.** The APK writes `results.json` (schema [`results.schema.json`](results.schema.json)) to `/sdcard/Android/data/edith.selftest/files/results/<run_id>/`; `bringup.sh` pulls it to `runs/bringup/<ts>/glasses/`. Host-side T0–T4 write `bringup.json` (schema [`bringup.schema.json`](bringup.schema.json)). The peer protocol is [`PROTOCOL.md`](PROTOCOL.md).
- **T8 heading.** Azimuth from `TYPE_ROTATION_VECTOR` (fallback: `GEOMAGNETIC_ROTATION_VECTOR`, then accelerometer + magnetometer), remapped for a display facing the eye (`remapCoordinateSystem(AXIS_X, AXIS_Z)`, i.e. the wearer's forward); the unremapped azimuth is logged too, because the glasses' axes are UNVERIFIED. Error = `wrap180(measured − truth)`; drift = the largest `|wrap180(h − h₀)|` over the still window.
- **T10 sustained fps.** Frames delivered to a YUV `ImageReader` per 10 s window; "sustained" is the minimum window after the first 2 s.
- **T12 reconnect.** The peer stamps when it starts accepting again (`back_at`) and the first `t12.hello` after it; reconnect = the difference, on the peer clock. The glasses retry every 250 ms.
- **T18 energy.** `ΔP = V × (|I_load| − |I_idle|)` from `CURRENT_NOW` (units inferred, below) and `voltage_mv`; mJ/inference = `ΔP × t_inference`. Units: |I| > 20 000 at a few hundred mW ⇒ µA, else mA (both logged). Sign: the sign of `CURRENT_NOW` while `status=discharging`. Update period: the median time between changes of the value, sampled every 50 ms.
