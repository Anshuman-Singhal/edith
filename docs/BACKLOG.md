# Backlog

Open items only, checked against the code on 2026-11-29. Add an item when you find one; delete it
in the commit that closes it. Deliverables (D9, D10b, D14–D23) are tracked in
[STATUS.md](STATUS.md) and [PLAN.md §5.3](PLAN.md#53-deliverables-and-acceptance-tests), not here.
The per-workstream request files this replaces are in git history (removed in the commit that
added this file).

| # | Item | Status | Where | Done when |
|---|---|---|---|---|
| 1 | **Pin the PX4 .deb sha256** for v1.18.0-rc2 (or the final release); the sandbox could not read the release digest | open, blocks D15 | `tools/install_px4.sh:16` (`PX4_DEB_SHA256`, `TODO(D15)`) | the 64-hex digest is committed; `EDITH_PX4_APPROVED=yes tools/install_px4.sh --dry-run` prints the URL and the pinned hash |
| 2 | **Confirm the L28 noise gate** (10 dB press SNR; it refuses about half of the presses at exactly 10 dB and reads 3–5 dB low on stationary noise) | open, waiting on Om | `companion/edith_companion/voice/snr.py`, voice spec §5/§7.2, DECISIONS L28 | Om accepts or changes threshold and estimator; L28 is no longer marked interim |
| 5 | **`CommandIntent.parsed` nullable**: today `say_again`/`rejected` intents carry a placeholder `{kind: command, params: {}}` and consumers must read `result` first | open, not blocking | `schemas/v1/CommandIntent.schema.json` (`parsed` required); `companion/edith_companion/intent/parser.py:369` | the schema allows `parsed: null`; the parser emits null for non-`ok` results; valid + invalid fixtures; consumers unchanged (they already check `result`) |
| 6 | **`params.range_m` for the HUD map command**: the range is encoded in the verb (`map_250` … `map_2000`) | open, not blocking | `intent/parser.py:253`; `Parsed.params` in `CommandIntent.schema.json` | `{kind: hud, verb: map, params: {range_m: 500}}` on the wire; fixtures and the HUD projector's `MAP_RANGES_M` check use it |
| 10 | **`--emulator` runs still attach FakeGlasses** (SAF-5b): the supervisor's FakeGlasses connects after the emulator, becomes the active glasses session, and auto-sends `card_shown`, so a confirm can pass before the emulator drew the card. Mock-only (the supervisor refuses `--emulator` with non-mock assets), so not a vehicle risk | open | `tools/edith_tools/supervisor/__init__.py` (glasses attach ~l.643) | with `--emulator`, the panel drives the companion through `PanelGlasses` (`/ui/say`, `/ui/stop`) like `--demo --glasses`, and the emulator is the only glasses session; scripted runs with `--emulator` are refused or use the same path |
| 11 | **HUD ETA from the scenario's vehicle profile**: `HudSettings.cruise_mps` (the `SENT · ETA` estimate) defaults to 10 m/s, the `MPC_XY_CRUISE` of `quad_sim`, but nothing sets it from the profile the scenario names | open, not blocking | `companion/edith_companion/__main__.py` (`cfg.apply_profile`); `hud/projector.py` `HudSettings.cruise_mps` | `edith up` sets the projector's `cruise_mps` from the profile's `MPC_XY_CRUISE`, with a test |
