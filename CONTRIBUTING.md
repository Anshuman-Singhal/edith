# Contributing to E.D.I.T.H.

Thanks for helping. Five minutes on this page keeps your work from colliding with work already in progress.

## Start here

1. Read [docs/STATUS.md](docs/STATUS.md): what's done, what's being built right now, and which folders are **locked**.
2. Pick a task from [docs/HELP_WANTED.md](docs/HELP_WANTED.md) and claim it, or talk to the lane owner in [docs/OWNERS.yaml](docs/OWNERS.yaml).
3. Skim [docs/PLAN.md](docs/PLAN.md) §0–§1 for the product and architecture. The specs in `docs/spec/` go deeper.

## Rules of the road

1. **Never push to `main`.** Work on a branch named `<your-name>/<topic>` and open a pull request. Only Anshuman merges to `main`.
2. **Don't edit locked lanes.** Folders marked 🔒 in STATUS.md are being written by Claude right now. An edit there, even on a branch, will conflict. Put ideas in `contrib/proposals/` instead.
3. **One owner per file.** `docs/OWNERS.yaml` names exactly one workstream for every file, and `./edith test lint` fails if a new file has no owner or two. Outside `contrib/`, the owner reviews your PR.
4. **Contracts are shared.** Never change `schemas/`, `common/`, `pyproject.toml` or `uv.lock` directly. Ask in `docs/requests/<ws>.md` ([how](docs/requests/README.md)).
5. **No binaries in git.** Audio, video, images, models, datasets, APKs and the RayNeo SDK go in the team Drive or get fetched by script. The lint rejects them.
6. **Stay in scope.** We build awareness, ISR tasking, navigation and alerting. We do not build weapons employment, targeting, fire control or autonomous engagement. We do not build facial recognition or biometric identification. Every drone command needs a human confirmation. Everything flies in simulation only.
7. **No sensitive material.** No CUI, ITAR-marked documents or unit specifics, in the repo or in interviews (PLAN §7.1).

## Setup

```bash
git clone https://github.com/Anshuman-Singhal/edith.git && cd edith
curl -LsSf https://astral.sh/uv/install.sh | sh        # if you don't have uv
uv sync --all-extras
./edith doctor --skip-android                          # drop the flag if you'll build the glasses app
./edith test lint && ./edith test unit
```

Every PR must pass `./edith test lint` and `./edith test unit`. Building the glasses app needs JDK 21 and the Android SDK; see [docs/bringup/INSTALL.md](docs/bringup/INSTALL.md).

## Pull requests

- Keep each PR to one topic, and tag the lane owner as reviewer.
- Say what you changed, how you tested it, and anything still UNVERIFIED.
- Non-code work (`contrib/`) can be Markdown plus links. Put large files in the Drive and link them.
