# E.D.I.T.H.

**The intelligence hub for the battlefield operator.** Lightweight AR glasses (RayNeo X3 Pro)
that bring comms, maps, drones and AI analysis into one voice-driven heads-up display. Penn M&T
senior design (Team 76), Phase 0: everything runs in simulation.

Scope is awareness, ISR tasking, navigation and alerting. No weapons employment, targeting,
fire control or autonomous engagement; no facial recognition or biometric identification. Every
asset command needs an explicit human confirmation (safety stop excepted).

## Start here

- **Where things stand:** [docs/STATUS.md](docs/STATUS.md): what's built, what was fixed in review, known issues, what's next
- **How each part works:** [docs/walkthroughs/](docs/walkthroughs/), one runnable page per area:
  [repo](docs/walkthroughs/repo.md) ·
  [companion and the live demo](docs/walkthroughs/companion-and-demo.md) (the Presenter guide) ·
  [voice, intent, safety](docs/walkthroughs/voice.md) ·
  [sim](docs/walkthroughs/sim.md) ·
  [perception](docs/walkthroughs/perception.md) ·
  [TAK](docs/walkthroughs/tak.md) ·
  [alerts and HUD](docs/walkthroughs/hud.md) ·
  [glasses](docs/walkthroughs/glasses.md)
- **The plan and the specs:** [docs/PLAN.md](docs/PLAN.md), [docs/spec/](docs/spec/), decisions in [docs/council/DECISIONS.md](docs/council/DECISIONS.md)
- **Open work:** [docs/BACKLOG.md](docs/BACKLOG.md). **How changes land:** [CONTRIBUTING.md](CONTRIBUTING.md)

The repo is maintained by Anshuman and Claude; the rest of the team follows along from these pages.
Using Claude to follow along? Point it at [CLAUDE.md](CLAUDE.md) first.

## Layout

| Path | What |
|---|---|
| `glasses/` | Kotlin: glasses HUD app, HUD core, shared input/session modules, desktop emulator, self-test APK |
| `companion/` | Python companion: voice → intent → safety gate → assets; perception; alerts; TAK |
| `sim/`, `scenarios/` | MockVehicle, link shaper, synthetic camera, scenarios (PX4 SIH is approval-gated) |
| `ml/`, `bench/` | Detection model pins, evaluation for the year goals |
| `common/`, `schemas/` | Shared wire contracts, geo, clock, ports |
| `tools/` | `./edith` CLI, supervisor, fakes, fetch scripts |
| `docs/` | Plan, specs, status, backlog, walkthroughs, council record, glasses bring-up, voice recording script |

## Quick start

```bash
uv sync --all-extras
./edith doctor --skip-android          # drop the flag if you'll build the glasses app
./edith test lint && ./edith test unit
./edith up --headless --scenario scenarios/demo_vignette.yaml --assets mock --detector gt --speed 4   # the demo scenario, ~100 s, 19 checks
./edith up --demo                      # live presenter mode (typed); see the Presenter guide
```

Glasses day one: [docs/bringup/INSTALL.md](docs/bringup/INSTALL.md) and
[docs/bringup/CHECKLIST.md](docs/bringup/CHECKLIST.md).

Binaries, models, datasets and the RayNeo SDK are never committed; `./edith fetch ...` downloads
them with pinned hashes.
