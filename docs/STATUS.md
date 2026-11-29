# Build status

_Last updated 2026-11-29 (all P0 deliverables built). Maintained by Anshuman (WS-A). Update this file in the same PR that changes a lane._

## Summary

The plan is finished: [PLAN.md](PLAN.md) v3, signed off by all eight reviewers in [docs/council/](council/). The build (Phase B) is about one-third done. Everything on `main` passes `./edith test lint` and `./edith test unit` (about 1,140 tests).

The **glasses self-test APK is ready** for the first session with the hardware. [bringup/INSTALL.md](bringup/INSTALL.md) explains how to install it and [bringup/CHECKLIST.md](bringup/CHECKLIST.md) lists what to test. Build the APK with `./edith glasses dist --selftest`, or ask Anshuman for the copy whose hash has been checked.

## Deliverables

P0 means needed before the first end-to-end demo. P1 and P2 come later (PLAN §5.3).

| # | What | Owner | Status | Where |
|---|---|---|---|---|
| D0 | uv workspace, `./edith` CLI, lints, OWNERS | A · Anshuman | ✅ on main | `pyproject.toml`, `tools/edith_tools/cli/`, `tests/lint/` |
| D1 | Wire contracts: 31 JSON schemas, 140 fixtures, pydantic models, geo, clock | A · Anshuman | ✅ on main | `schemas/`, `common/edith_common/` |
| D2 | Sim: MockVehicle, link shaper (jamming), scenarios + lint | D · Simon | ✅ on main | `sim/`, `scenarios/`, `common/edith_common/px4/` |
| D4 | Voice grammar: normalizer, Lark grammar, resolver, read-back rows, 738 synthetic + 180 Moonshine fixtures | C · Om | ✅ on main | `companion/edith_companion/intent/` |
| D8 | Perception: YOLOX, tiler, ground-plane tracker, geolocation, fusion, friendly filter | E · Anshuman | ✅ on main | `companion/edith_companion/perception/`, `ml/` |
| D13a | Glasses bring-up kit: self-test APK (T5–T14), host peer, `bringup.sh`, install docs | G · Arjun | ✅ on main | `glasses/`, `docs/bringup/` |
| D3a | Companion runtime: gateway, bus, event log, MAVLink adapter, supervisor | B · Arjun | ✅ on main | `companion/edith_companion/{gateway,bus,eventlog,world,assets}/`, `tools/edith_tools/supervisor/` |
| D3b | Safety core: confirm gate, safety stop, invariant monitor | C · Om | ✅ on main | `companion/edith_companion/safety/` |
| D3c | Alert ranker + HUD projector | H · Alisha | ✅ on main | `companion/edith_companion/{alerts,hud}/` |
| D5 | TAK/CoT, link monitor, outbox, fake router, teammate sim | F · Simon | ✅ on main | `companion/edith_companion/tak/`, `tools/edith_tools/cot_router.py` |
| D7 | Synthetic camera (RTP H.264 + frame IDs, NAIP or procedural basemap) | D · Simon | ✅ on main | `sim/edith_sim/simd/` |
| D10a | Moonshine ASR + lure suite + L28 noise gate (voice confirm refused below 10 dB SNR → touch confirm). Lure bar met: 0/286 lure confirms, 6.7% false rejects. Wired into the runtime | C · Om | ✅ on main (Om to review L28) | `companion/edith_companion/voice/` |
| D11 | Kotlin HUD core + desktop emulator + goldens (provisional until Alisha approves) | H · Alisha | ✅ on main | `glasses/hud-core/`, `glasses/emulator-desktop/` |
| D12 | Glasses HUD app (input FSM, push-to-talk with pre-roll, stereo compositor); `rayneo` + `generic` APKs | G · Arjun | ✅ on main (unverified on device) | `glasses/app-android/` |
| D6 | End-to-end vignette: all 19 scenario checks pass (`./edith test e2e`); live presenter mode `./edith up --demo` | B · Arjun | ✅ on main | `tools/edith_tools/supervisor/`, `tests/e2e/` |
| D13b | Full self-test T5–T18 + voice/BT/luminance additions (selftest 0.2.0) | G · Arjun | ✅ on main (unverified on device) | `glasses/selftest/`, `docs/bringup/CHECKLIST.md` |
| D9, D10b, D14, D16, D19 | P1: goal-2 bench, noise bake-off, TFLite export, placement bench, cost model | various | not started | — |
| D15 | PX4 SIH runs | D · Simon | waiting for approval and a team laptop | `tools/install_px4.sh` |
| D17–D23 | P2 (Gazebo, TTS, OTS, follow-me, Pareto, SALUTE) | various | not started | — |

## Lanes: who may edit what right now

A **locked** lane is being written by Claude right now. Don't edit those files, even on a branch, until the lane shows ✅ here. Two people editing the same file in parallel is the one way to lose work. An **open** lane belongs to its owner in [OWNERS.yaml](OWNERS.yaml), and changes go through a PR the owner reviews.

| Lane (paths) | State |
|---|---|
| `companion/edith_companion/{gateway,bus,eventlog,world,assets,config}/`, `tools/edith_tools/{supervisor/,fake_glasses.py}`, `tools/edith_tools/commands/b.py`, `tests/e2e/` | 🟢 open: Arjun |
| `companion/edith_companion/safety/`, `companion/tests/safety/` | 🟢 open: Om |
| `companion/edith_companion/{alerts,hud}/`, `companion/tests/{alerts,hud}/` | 🟢 open: Alisha |
| `companion/edith_companion/tak/`, `sim/edith_sim/teammates/`, `tools/edith_tools/cot_router.py` | 🟢 open: Simon |
| `sim/edith_sim/simd/` | 🟢 open: Simon |
| `companion/edith_companion/voice/` | 🟢 open: Om |
| `glasses/hud-core/`, `glasses/emulator-desktop/` | 🟢 open: Alisha |
| `glasses/app-android/` | 🟢 open: Arjun |
| `schemas/`, `common/` | 🟢 open: changes go through Anshuman ([requests/README.md](requests/README.md)) |
| `sim/` (except simd, teammates), `scenarios/` | 🟢 open: Simon |
| `companion/edith_companion/intent/` | 🟢 open: Om |
| `companion/edith_companion/perception/`, `ml/`, `bench/` | 🟢 open: Anshuman |
| `glasses/selftest/`, `glasses/platform-*/`, `docs/bringup/` | 🟢 open: Arjun |
| `contrib/` | 🟢 open to anyone: research, data manifests, proposals ([HELP_WANTED.md](HELP_WANTED.md)) |

## What runs today

```bash
uv sync --all-extras
./edith doctor                    # add --skip-android on a Python-only machine
./edith test lint && ./edith test unit && ./edith test contract
./edith scenario lint scenarios/*.yaml        # demo timing limits hold at --speed 4
./edith glasses selftest --serve              # host peer for the glasses self-test
./edith glasses dist --selftest               # needs the Android SDK + RayNeo SDK zip
```

`./edith up --headless --scenario scenarios/demo_vignette.yaml --assets mock --detector gt --speed 4` runs the full demo scenario in about 100 s and checks 19 expectations (exit 0 = all pass). `./edith up --demo` is the live presenter mode (add `--mic` to speak, `--glasses` to drive the real glasses; see the Presenter guide in docs/walkthroughs/b.md): type commands ("drone one scout nai one", "confirm", "abort abort", `/jam drone2 25`, `/tap triple`) and watch the panel.

## Known issues

- `./edith test integration`: the TAK partition test is timing-sensitive and failed 1 run in 4 on the 2-CPU build box while other heavy jobs ran; it passes on reruns.
- Nothing on the glasses side (HUD app, self-test 0.2.0) has run on the real X3 Pro yet; device facts stay UNVERIFIED until session 1 results come back.
- L28 (noise gate for voice confirm) is an interim ruling; Om to confirm the 10 dB threshold.

## Waiting on people, not code

- **Glasses session 1** (Arjun lead, Om T9, Alisha T5): run the CHECKLIST G0 tests and send results back (`tools/bringup.sh --pull-only`). These answer the open hardware questions: stereo layout, temple events, mic quality.
- **PX4:** approve it in this workspace, or run D15 on a native-Linux team laptop (the Dec 12 gate).
- **Purchases** (PLAN §7.1): router, power bank, USB-C data cable, SPL meter, speaker, IR thermometer, BT push-to-talk button, forearm phone mount.
- **IRB** request draft (Alisha), and interviews (Simon, guardrails in PLAN §7.1).
