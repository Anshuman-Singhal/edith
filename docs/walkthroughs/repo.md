# Walkthrough: repo, contracts, lints

```bash
git clone git@github.com:Anshuman-Singhal/edith.git && cd edith
uv sync --all-extras          # Python 3.13 workspace; uv installs the interpreter if needed
./edith doctor --skip-android # toolchain, free ports (drop the flag to also check the Android SDK + adb)
./edith test lint             # ruff + no-binaries + truth-import + NC-artifact + schema + layout lints
./edith test unit             # Python unit tests (no network, no data/)
./edith test contract         # schemas + fixtures + pydantic round-trip; adapter contract vs MockVehicle
```

- **Contracts:** `schemas/v1/*.schema.json` are the source of truth; `common/edith_common/models.py`
  mirrors them in pydantic and `schemas/fixtures/` holds valid/invalid fixtures for Python and
  Kotlin. Change all three together ([CONTRIBUTING.md](../../CONTRIBUTING.md)).
- **Shared helpers** in `common/edith_common/`: `ports` (`port()`, `random_base()` for tests),
  `paths.repo_root()`, `io` (JSONL reader/tail, YAML 1.2 `load_yaml`), `clock.ScaledClock`, `geo`,
  `camera`, `px4/` (MAVLink modes, encoders, the MOTION/SAFE/CONFIG classifier).
- **CLI:** `./edith` → `tools/edith_tools/cli/main.py`; subcommands route to
  `tools/edith_tools/commands/<letter>.py` (the letters are the Phase B workstreams: b runtime, c
  voice/bench, d sim, e perception, f TAK/cost, g glasses, h HUD emulator). `./edith --help` lists
  them; P1 commands print "not built (P1)".
- **Open work:** [BACKLOG.md](../BACKLOG.md). Where things stand: [STATUS.md](../STATUS.md).
