# Build status

_Last updated 2026-11-29, after code review rounds 1 and 2. Maintained by Anshuman and Claude; update it
in the commit that changes a deliverable or a known issue._

## Summary

The plan is finished: [PLAN.md](PLAN.md) v3, signed off by all eight reviewers in
[council/](council/). **Every P0 deliverable is built** and the demo scenario passes end to end
in simulation. A full code review (round 1, six reviewers) found 103 issues; a second round verified the fixes,
found ~30 regressions and gaps, and those are fixed too (see [Review round 1](#review-round-1) and
[Review round 2](#review-round-2)). Final run: every tier green, the e2e tier 3 times in a row,
and `./edith glasses test` green.
Nothing has run on the real glasses yet: the **self-test APK is ready for session 1**
([bringup/INSTALL.md](bringup/INSTALL.md), [bringup/CHECKLIST.md](bringup/CHECKLIST.md); build it
with `./edith glasses dist --selftest` or ask Anshuman for the copy whose hash has been checked).

Tests on `main` (counts from the 2026-11-29 runs on the 2-CPU build box):

| Tier | Tests | Notes |
|---|---|---|
| `./edith test lint` | ruff + 15 | no binaries, truth import, NC artifacts, schemas, layout |
| `./edith test unit` | 1,719 passed, 6 skipped | ≈120 s here; skips need `./edith fetch voice` or `models/` |
| `./edith test contract` | 163 | schema/fixture/pydantic + adapter-vs-Mock |
| `./edith test integration` | 10 | TAK partition/TCP/multicast, gateway heartbeat rate, linkshaper UDP, supervisor skeleton, demo voice paths, WAV → Mock |
| `./edith test e2e` | 3 | the demo vignette, 19 expects, ≈100 s; `--demo --glasses --video on` with a simulated glasses client (panel input < 200 ms for the first 20 s, typed card + `/touch` dispatches); a `video: on` headless run keeps its FakeGlasses session; ≈165 s in all |
| `./edith test voice` | 11 | `slow` / `needs_data` voice suites: audio lure suite (the L28 bar), gazetteer, ASR, demo voice; needs `./edith fetch voice` (fails without it); CI runs it weekly and on `workflow_dispatch` (job `voice`). The perception/render latency `slow` tests are for a quiet box and are in no tier |
| `./edith test golden`, `android` | Gradle | HUD goldens + lints, JVM/Robolectric, APKs; run in CI without the RayNeo SDK |

## What's built

P0 means needed before the first end-to-end demo; P1 and P2 come later (PLAN §5.3).

| # | What | Status | Where |
|---|---|---|---|
| D0 | uv workspace, `./edith` CLI, lints | ✅ | `pyproject.toml`, `tools/edith_tools/cli/`, `tests/lint/` |
| D1 | Wire contracts: 31 JSON schemas, 144 fixtures, pydantic models, geo, clock, ports | ✅ | `schemas/`, `common/edith_common/` |
| D2 | Sim: MockVehicle, link shaper (jamming), scenarios + lint | ✅ | `sim/`, `scenarios/`, `common/edith_common/px4/` |
| D3a | Companion runtime: gateway, bus, event log, MAVLink adapter, supervisor (`edith up`) | ✅ | `companion/edith_companion/{gateway,bus,eventlog,world,assets}/`, `tools/edith_tools/supervisor/` |
| D3b | Safety core: confirm gate, proposal FSM, safety stop, invariant monitor | ✅ | `companion/edith_companion/safety/` |
| D3c | Alert engine + HUD projector | ✅ | `companion/edith_companion/{alerts,hud}/` |
| D4 | Voice grammar: normalizer, Lark grammar, resolver, read-back rows; 738 synthetic + 180 Moonshine fixtures | ✅ | `companion/edith_companion/intent/` |
| D5 | TAK/CoT, link monitor, durable outbox, fake router, teammate sim | ✅ | `companion/edith_companion/tak/`, `tools/edith_tools/cot_router.py` |
| D6 | End-to-end vignette (19/19 expects, `./edith test e2e`); live presenter mode `./edith up --demo [--mic\|--wav\|--glasses]` | ✅ | `tools/edith_tools/supervisor/`, `tests/e2e/` |
| D7 | Synthetic camera: RTP H.264 + frame ids, NAIP or procedural basemap | ✅ | `sim/edith_sim/simd/` |
| D8 | Perception: YOLOX, tiler, ground-plane tracker, geolocation, fusion, friendly filter | ✅ | `companion/edith_companion/perception/`, `ml/` |
| D10a | Moonshine ASR, voice service, L28 noise gate (voice confirm refused below 10 dB → touch confirm); lure bar met: 0/286 lure confirms, 6.7 % false rejects | ✅ | `companion/edith_companion/voice/` |
| D11 | Kotlin HUD core + desktop emulator + goldens (provisional until Alisha approves) | ✅ | `glasses/hud-core/`, `glasses/emulator-desktop/` |
| D12 | Glasses HUD app (input FSM, push-to-talk with pre-roll, stereo compositor); `rayneo` + `generic` APKs. Session, link and input code live in the shared `:hud-session` / `:input-fsm` modules that the emulator also runs | ✅ (unverified on device) | `glasses/app-android/`, `glasses/hud-session/`, `glasses/input-fsm/` |
| D13a/b | Glasses bring-up kit and full self-test T5–T18 + voice/BT/luminance additions (selftest 0.2.0) | ✅ (unverified on device) | `glasses/selftest/`, `docs/bringup/` |
| D15 | PX4 SIH runs | waiting for approval, a team laptop and the pinned .deb hash | `tools/install_px4.sh` |
| D9, D10b, D14, D16, D19 | P1: goal-2 bench, noise bake-off, TFLite export, placement bench, cost model | not started | — |
| D17–D23 | P2: Gazebo, TTS, OTS, follow-me, Pareto, SALUTE | not started | — |

### What runs today

```bash
uv sync --all-extras
./edith doctor --skip-android                 # drop the flag on a machine with the Android SDK
./edith test lint && ./edith test unit && ./edith test contract
./edith scenario lint scenarios/*.yaml        # demo timing limits hold at --speed 4
./edith up --headless --scenario scenarios/demo_vignette.yaml --assets mock --detector gt --speed 4
./edith up --demo                             # typed presenter mode; --mic, --wav, --glasses
./edith glasses selftest --serve              # host peer for the glasses self-test
./edith glasses dist --selftest               # needs the Android SDK + RayNeo SDK zip
```

The headless run takes about 100 s and checks 19 expectations (exit 0 = all pass). The live
modes are in the [Presenter guide](walkthroughs/companion-and-demo.md#presenter-guide): type
commands ("drone one scout nai one", "confirm", "abort abort", `/jam drone2 25`, `/tap triple`)
and watch the panel.

## Review round 1

A six-area code review (repo, runtime, safety, perception, sim/TAK, glasses) on 2026-11-29.
Rulings from it are [DECISIONS.md](council/DECISIONS.md) L29–L31. Fixed and merged:

- **Supervisor and demo (RUN-3..6, 8..12, 14..21):** FakeGlasses notices a dead companion; a
  mistyped presenter line never ends the demo; `edith up` refuses stale companions, taken ports,
  reused run dirs and bad `--port-base` values, stops every child on Ctrl-C/SIGTERM, and passes
  the scenario's profile, origin and spawn points to every Mock and the companion; the panel
  shows glasses connects, ASR failures and a dead companion.
- **Tokens (L30, supervisor side):** every `edith up` makes a random token (printed, and in
  `runs/<ts>/token`, mode 600) unless `--token` is given; `/ui/*` calls carry it as a Bearer
  header. Typed "confirm" in `--demo --glasses` is refused (L29); `/touch` is the presenter's
  confirm.
- **Perception and alerts (PER-1..15, L31):** confirmed tracks are lost after 8 s without a hit
  or when CE90 outgrows max(50 m, 2× CE90 at the last hit); empty frames are processed and silent
  feeds expire; friend-associated alerts are withdrawn; close contacts escalate; one DISMISS owner
  (the alert engine); `--detector yolox` really runs YOLOX; tentative tracks are not drawn;
  pseudo tracks never reach TAK.
- **Sim and TAK (STK-1..20):** the scope guard holds on outbox recovery; mesh mode sends before
  a peer is heard; the outbox is durable and bounded; the TAK partition test no longer depends on
  timer phase; the Mock survives malformed commands and flies orbits like PX4; scenario lint
  catches duplicate ids, unknown `on:` kinds and events that never fire.
- **Glasses (GLS-1..16):** a toast no longer clears an open card; the glasses say why a press was
  aborted and the companion discards any press not ended by `up`/`key_up`/`cap`; PTT is capped and a lost BT key-up cannot wedge it; day-one failures show on the HUD; the
  APK and the emulator share `:input-fsm` and `:hud-session`, and the self-test replays touches
  through the HUD's own `InputFsm`.
- **Repo (REPO-1, 2, 4, 6, 8–13):** port bases can no longer overflow 65535; the e2e CPU gate
  applies only on the 2-CPU box (`EDITH_STRICT_CPU=1`); empty test tiers fail; CI runs both jobs
  in parallel with a Gradle cache; dependency lists match imports (fonttools, sherpa-onnx and
  pytak dropped); the five-owner lane process, request files and ownership lint are gone in
  favour of [CONTRIBUTING.md](../CONTRIBUTING.md) and [BACKLOG.md](BACKLOG.md); docs match the
  code.
- **Backlog 5, 6, 10, 12, 13 (2026-11-29):** `CommandIntent.parsed` is null for non-`ok` results and the HUD map range is `params.range_m` (applied to the projector); `--demo --emulator` drives the companion through `PanelGlasses` with the emulator as the only glasses session (scripted emulator runs refused); the TAK outbox deletes rows only after sending and flushes in batches that yield to the loop; concurrent runs get flock-reserved port bases that never share a port.
- **Simplifications:** one text-fit module, one camera model, one bearing helper, shared
  `edith_common` helpers (`ports.random_base`, `paths.repo_root`, `io` JSONL reader and YAML 1.2
  loader).

- **Safety core and gateway (SAF-1..18, RUN-1/2/7/13/14, REPO-3/7, L29/L30):** a triple tap
  after a reconnect always stops; stops never wait behind a broken timer or a stuck card, and each
  asset holds independently; the frozen observe target is what the gate checks; only the active
  glasses session counts; a failed hold raises a WARNING; per-session send queues and a 2 s
  WebSocket heartbeat close dead clients; browser `Origin`s are refused and `/ui/*` are loopback +
  Bearer + JSON; companion touch confirm is stamped by the companion (`/ui/touch/down|up`); cards
  show SENT/ACK/NO ACK/NOT SENT/CANCELLED; digital silence can't fake a quiet press; one MAVLink
  classifier table; an in-process wiring test runs the real companion against Mock in ~3 s.
- **Safety round 2 (R2-1..6, L32/L33):** stops work from every glasses session (a reconnecting device replaces its old session; the newest remaining is promoted), an aborted press can still stop, silence anywhere in a press is not noise, no fixed token, `./edith stop` is HOLD ALL from any terminal, a WARNING toast kills the open card, and the safety core is the one MOTION authority.

## Review round 2

Four reviewers re-checked every round-1 finding (≈150 IDs: ~140 verified, the rest finished in
round 2) and a presenter dry run walked every demo mode from a fresh clone. New rulings L32
(an aborted press can still stop, never confirm) and L33 (stops from any authenticated glasses
session; a newer glasses session closes the one it replaces) are in
[DECISIONS](council/DECISIONS.md). Fixed in round 2:

- **Safety:** stops from every glasses session; aborted presses still stop; the L28 SNR gate
  ignores digital silence anywhere in a press; any WARNING (alert or toast, e.g. HOLD FAILED)
  invalidates an open card; no default token; `ui.*` results logged after the verdict;
  `./edith stop` holds everything from any terminal; HUD/control frames go before video.
- **Demo:** simd renders and encodes in child processes, so the supervisor loop never stalls
  (panel input < 200 ms; video-on runs no longer drop the glasses session); the panel never
  scribbles over the presenter's typing; the banner gives `bringup.sh --hud --peer-ip --port
  --token`; video is off in `--demo --glasses` unless asked (`--video on` for the drone inset).
- **Perception:** the scheduler decides on frame time (no dropped batches at speed 4; the deer
  is alerted on its first pass); tasked mode follows the real task status; detector errors are
  surfaced.
- **TAK and sim:** the durable outbox keeps provenance, so a restarted companion never re-sends a
  friend's track and never drops a human MARK; enqueue is ~0.05 ms at the cap; the Mock denies
  non-finite/absurd commands and never goes NaN.
- **Glasses:** prefs store only provisioned keys (old devices drop the stale `temple_confirm`);
  BT PTT recovers after a mic failure; link shutdown and re-provisioning are safe; a WARNING
  toast over a card takes the banner.
- **Test flakes:** the e2e TAK-flush expect anchors on the link change's own time.

## Known issues

- Nothing on the glasses side (HUD app, self-test 0.2.0) has run on the real X3 Pro; device facts
  stay UNVERIFIED until session 1 results come back.
- Peak CPU in the e2e is only reported on shared CI runners; the < 170 % gate needs
  `EDITH_STRICT_CPU=1` on the 2-CPU box.
- PyAV's bundled FFmpeg may contain GPL parts, and the companion imports it at run time
  ([LICENSES.md](LICENSES.md)); fine for Phase 0, to resolve before Phase 1 ships.
- `--assets px4` is refused outside `--dry-run` until D15.

## What's next

1. **Glasses session 1** (Anshuman + Claude, step by step): run the CHECKLIST G0 tests and pull the
   results (`tools/bringup.sh --pull-only`). They answer the open hardware questions:
   stereo layout, temple events, mic quality. Then the HUD app on the device (INSTALL.md §7).
2. **PX4 approval:** approve PX4 in this workspace, or run D15 on a native-Linux team laptop
   (the Dec 12 gate); pin the .deb hash first ([BACKLOG](BACKLOG.md) #1).
3. **Presentation:** rehearse `./edith up --demo --glasses` from the
   [Presenter guide](walkthroughs/companion-and-demo.md#presenter-guide) once session 1 confirms
   the HUD works on the glasses; `./edith doctor --skip-android --demo` on the presenting laptop
   the day before.

### Waiting on people, not code

- **Real voices:** 5+ speakers read [voice/recording-script.md](voice/recording-script.md) (quiet
  room and near noise, written consent each); recordings go to the team Drive, rows to
  [voice/manifest.csv](voice/manifest.csv).
- **Purchases** (PLAN §7.1): router, power bank, USB-C data cable, SPL meter, speaker, IR
  thermometer, BT push-to-talk button, forearm phone mount.
- **IRB** request draft and operator interviews (guardrails in PLAN §7.1).
- **ATAK on the LAN:** an ATAK-CIV phone on the same Wi-Fi shows a multicast CoT point, a re-sent
  point moves, and a `t-x-d-d` delete removes it (interfaces §7 open question).
