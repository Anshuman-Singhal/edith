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
| 4 | **Fence read-back in the shared MAVLink classifier** (REPO-3): `MISSION_REQUEST_LIST` / `MISSION_REQUEST_INT` / `MISSION_ACK` of the fence type are CONFIG in `edith_common.px4.classify`, so the linkshaper wire log agrees with the companion | in progress (safety fixes branch) | `common/edith_common/px4/classify.py`; the overlay `_FENCE_READ` in `companion/edith_companion/assets/outbound.py:44,66` | `classify()` returns CONFIG for fence read-backs and None for mission-type ones (test in `common/tests/px4/`); `_FENCE_READ` and the dead `COMMAND_CLASS`/`MESSAGE_CLASS` tables are gone |
| 5 | **`CommandIntent.parsed` nullable**: today `say_again`/`rejected` intents carry a placeholder `{kind: command, params: {}}` and consumers must read `result` first | open, not blocking | `schemas/v1/CommandIntent.schema.json` (`parsed` required); `companion/edith_companion/intent/parser.py:369` | the schema allows `parsed: null`; the parser emits null for non-`ok` results; valid + invalid fixtures; consumers unchanged (they already check `result`) |
| 6 | **`params.range_m` for the HUD map command**: the range is encoded in the verb (`map_250` … `map_2000`) | open, not blocking | `intent/parser.py:253`; `Parsed.params` in `CommandIntent.schema.json` | `{kind: hud, verb: map, params: {range_m: 500}}` on the wire; fixtures and the HUD projector's `MAP_RANGES_M` check use it |
| 8 | **`HudState.proposal.queue` (optional `{count, warning, caution, advisory}`)**: while a card is open with no banner alert under it, a queued CAUTION's `+N` has nowhere to go | open, not blocking (the engine keeps the covered alert in `HudState.alert` with its queue) | `schemas/v1/HudState.schema.json`; `companion/edith_companion/alerts/`, `hud/projector.py`; `glasses/hud-core` `HudRenderer` | additive field + fixture; projector fills it; the card draws `+N`; a golden state covers it |
| 9 | **`HudState.proposal.eta_s` (optional)** for the `SENT · ETA 2 min` card state (hud spec §6) | open, not blocking (the glasses show `SENT · <CALLSIGN>`) | `HudState.schema.json`; `hud/projector.py`; `glasses/hud-core` `HudRenderer` | additive field + fixture; projector fills it from the adapter's estimate; golden for `SENT · ETA` |
