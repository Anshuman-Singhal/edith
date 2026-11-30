# Backlog

Open items only, checked against the code on 2026-11-29. Add an item when you find one; delete it
in the commit that closes it. Deliverables (D9, D10b, D14–D23) are tracked in
[STATUS.md](STATUS.md) and [PLAN.md §5.3](PLAN.md#53-deliverables-and-acceptance-tests), not here.
The per-workstream request files this replaces are in git history (removed in the commit that
added this file).

| # | Item | Status | Where | Done when |
|---|---|---|---|---|
| 1 | **Pin the PX4 .deb sha256** for v1.18.0-rc2 (or the final release); the sandbox could not read the release digest | open, blocks D15 | `tools/install_px4.sh:16` (`PX4_DEB_SHA256`, `TODO(D15)`) | the 64-hex digest is committed; `EDITH_PX4_APPROVED=yes tools/install_px4.sh --dry-run` prints the URL and the pinned hash |
