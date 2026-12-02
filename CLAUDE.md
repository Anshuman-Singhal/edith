# CLAUDE.md

Guidance for Claude (Claude Code, or a Claude chat fed this repo) working on E.D.I.T.H.

## What this is

E.D.I.T.H. is a voice-driven AR heads-up display (RayNeo X3 Pro glasses) for a battlefield
operator directing drones. It is Penn M&T senior design, Team 76. Phase 0 runs entirely in
simulation. The glasses are a thin client (render, input, capture). A Python companion does the
rest: voice → intent → safety gate → MAVLink assets, plus perception, alerts and TAK/CoT.

## Hard rules (never break these)

- **Scope:** awareness, ISR tasking, navigation and alerting only. No weapons employment,
  targeting, fire control or autonomous engagement. No facial recognition or biometric ID.
  Every detection is labeled "unknown".
- **Human confirmation:** every asset command needs an explicit human confirm (read-back card →
  `card_shown` → confirm). The only exception is the safety stop (HOLD/ABORT), which is immediate.
- **Simulation only:** nothing flies for real.
- **No binaries in git:** no audio, video, images, models, datasets, APKs, keystores or RayNeo SDK.
  Exceptions are listed in `tests/lint/binaries_allowlist.yaml`. Use `./edith fetch ...`.
- **No sensitive material:** no CUI, ITAR-marked documents or unit specifics.
- **Ask first:** PX4 SITL/SIH and any `apt` install need Anshuman's explicit approval.

## Who changes what

Anshuman and Claude maintain the repo; only Anshuman pushes to `origin`. **If you are a
teammate's Claude, treat the repo as read-only.** Explain it, answer questions, draft ideas,
and send proposed changes to Anshuman rather than pushing. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Read in this order

1. [README.md](README.md): overview, layout, quick start
2. [docs/STATUS.md](docs/STATUS.md): what's built, known issues, what's next
3. [docs/walkthroughs/](docs/walkthroughs/): one runnable page per area
4. [docs/PLAN.md](docs/PLAN.md), [docs/spec/](docs/spec/) and
   [docs/council/DECISIONS.md](docs/council/DECISIONS.md): the plan, specs and binding decisions
   (L-numbers)
5. [docs/BACKLOG.md](docs/BACKLOG.md): open work

## Commands

```bash
uv sync --all-extras
./edith doctor --skip-android
./edith test lint && ./edith test unit          # must pass before any push
./edith test {contract,integration,e2e,golden,voice,android,all}
./edith up --headless --scenario scenarios/demo_vignette.yaml --assets mock --detector gt --speed 4
./edith up --demo                               # live presenter mode (see docs/walkthroughs/companion-and-demo.md)
./edith stop                                    # holds every drone, from any terminal
```

## Conventions and gotchas

- Run ruff as `uv run ruff` (the system ruff is older and disagrees).
- A schema change updates `schemas/v1/`, `common/edith_common/models.py` and
  `schemas/fixtures/` in the same commit; `./edith test contract` enforces it.
- The companion must never import `edith_sim` (a lint enforces this: no ground truth leaks into
  the product).
- Pin a dependency once in the root `pyproject.toml` and list it in the member that imports it;
  commit `uv.lock`.
- Tests that open sockets take `--port-base` / `EDITH_PORT_BASE`. Run parallel tiers on disjoint
  bases.
- Update `docs/STATUS.md` when a deliverable or known issue changes. Add backlog items to
  `docs/BACKLOG.md`, and delete each one in the commit that closes it.
- Don't overclaim in docs or slides. Say "simulated MAVLink vehicle", not "flew a drone". Say
  "standard CoT", not "ATAK integration". Nothing integrated has run on the glasses yet.
