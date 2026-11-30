# Backlog

Open items only, checked against the code on 2026-11-29. Add an item when you find one; delete it
in the commit that closes it. Deliverables (D9, D10b, D14–D23) are tracked in
[STATUS.md](STATUS.md) and [PLAN.md §5.3](PLAN.md#53-deliverables-and-acceptance-tests), not here.
The per-workstream request files this replaces are in git history (removed in the commit that
added this file).

| # | Item | Status | Where | Done when |
|---|---|---|---|---|
| 1 | **Pin the PX4 .deb sha256** for v1.18.0-rc2 (or the final release); the sandbox could not read the release digest | open, blocks D15 | `tools/install_px4.sh:16` (`PX4_DEB_SHA256`, `TODO(D15)`) | the 64-hex digest is committed; `EDITH_PX4_APPROVED=yes tools/install_px4.sh --dry-run` prints the URL and the pinned hash |
| 14 | **`--emulator` with `--assets px4`** (PLAN §4.3 example) is refused at flag validation since the emulator now runs as the sole glasses session via `PanelGlasses` | open, with D15 | `tools/edith_tools/supervisor/` flag rules | when D15 wires PX4, allow `--demo --emulator --assets px4` on the same PanelGlasses path and update PLAN §4.3 |
