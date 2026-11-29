# Contributing to E.D.I.T.H.

Two maintainers write this repo: **Anshuman** and **Claude**. The rest of the team follows along
by reading: start at [README.md](README.md), then [docs/STATUS.md](docs/STATUS.md) and the
[walkthroughs](docs/walkthroughs/). Send ideas, results and questions to Anshuman; he commits
them.

## How changes land

- Small, self-contained changes may go straight to `main`. Anything larger goes on a branch
  (`<topic>` or `fix-<area>`) and is merged when CI is green. Only Anshuman pushes to `origin`.
- Before pushing: `./edith test lint && ./edith test unit` pass. CI also runs `contract`,
  `integration`, `e2e`, `golden` and `android`.
- A schema change updates `schemas/v1/`, `common/edith_common/models.py` and the fixtures under
  `schemas/fixtures/` in the same commit; `./edith test contract` enforces it.
- A dependency is pinned once in the root `pyproject.toml`, and the member `pyproject.toml` that
  imports it lists it, in the commit that adds the import (`uv lock`, then commit `uv.lock`).
- Open work lives in [docs/BACKLOG.md](docs/BACKLOG.md): add an item when you find one, and delete
  it in the commit that closes it.
- Update [docs/STATUS.md](docs/STATUS.md) when a deliverable or a known issue changes.

## Lints (`./edith test lint`)

ruff, plus `tests/lint/`: no binaries outside the allowlist (`binaries_allowlist.yaml`), the
companion never imports `edith_sim` (truth import), NC/research-only artifacts are `ship: false`,
every schema and fixture validates, and the repo layout (gitignored outputs, the `./edith` shim,
CLI routes).

## No binaries in git

Audio, video, images, models, datasets, APKs, keystores and the RayNeo SDK are never committed.
They go to the team Drive or are fetched by `./edith fetch ...` with pinned hashes. The only
exceptions are in `tests/lint/binaries_allowlist.yaml` (B612 font, Gradle wrapper, sprites, golden
PNGs).

## Scope

- We build awareness, ISR tasking, navigation and alerting. We do not build weapons employment,
  targeting, fire control or autonomous engagement, and we do not build facial recognition or
  biometric identification.
- Every asset command needs an explicit human confirmation (the safety stop excepted).
- Everything flies in simulation only.
- No sensitive material: no CUI, ITAR-marked documents or unit specifics, in the repo or in
  interviews (PLAN §7.1).

## Setup

```bash
git clone https://github.com/Anshuman-Singhal/edith.git && cd edith
curl -LsSf https://astral.sh/uv/install.sh | sh        # if you don't have uv
uv sync --all-extras
./edith doctor --skip-android                          # drop the flag if you'll build the glasses app
./edith test lint && ./edith test unit
```

Building the glasses app needs JDK 21 and the Android SDK; see
[docs/bringup/INSTALL.md](docs/bringup/INSTALL.md) and [docs/walkthroughs/glasses.md](docs/walkthroughs/glasses.md).
