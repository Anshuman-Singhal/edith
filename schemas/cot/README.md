# CoT fixtures

CoT is XML (TAK Protocol v0) out and XML + TAK Protocol v1 protobuf in, so it has no JSON Schema
here. The normative table (types, `how`, rates, stale, uids, retraction, scope guard) is
[interfaces §7](../../docs/spec/interfaces.md#7-cot-tak-protocol-v0-xml-out-v0-xml--v1-protobuf-in).

The fixtures live with the code that generates and checks them, in
[`companion/tests/tak/fixtures/`](../../companion/tests/tak/fixtures/) (no copy here):

- `golden_<row>.xml`, one per §7 row: `self`, `teammate_sim`, `own_quad`, `machine_vehicle`,
  `machine_person`, `human_mark`, `human_mark_lkp`, `human_reclassify`, `camera_spi`,
  `nai_point`, `delete`, `ping`, `pong`. Built by `edith_companion.tak.events` at
  T0 = 1795000000000 ms (2026-11-18T11:06:40Z).
- `inbound_atak_pli.xml` (an ATAK-CIV style PLI) and `inbound_mesh_v1.b64` (base64 text of a TAK
  v1 mesh frame `0xBF 0x01 0xBF` + protobuf).

`companion/tests/tak/test_tak_cot_golden.py` is the check; regenerate with
`EDITH_UPDATE_GOLDEN=1`. Every sim-sourced fixture's `remarks` starts with `EXERCISE` (C55).
