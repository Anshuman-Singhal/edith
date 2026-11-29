# WS-D requests and replies

## 2026-11-26 · WS-D → WS-B · FakeGlasses / supervisor seams (D2)
- what: `tools/edith_tools/fake_glasses.py` should satisfy `edith_sim.runner.GlassesPort`
  (`say(text)`, `touch(kind, duration_ms=None)`, `on_card_shown(cb)` with the proposal id,
  `on_alert_shown(cb)` with the alert id). The supervisor calls `ScenarioRunner.tick(sim_s)`,
  forwards GT events with `runner.on_gt("asset_mode", asset=, mode=)` /
  `on_gt("entity_in_fov", asset=, entity=, dwell_s=)`, and implements `LinkControl.jam(t_s,
  duration_s, links)` by `Shaper.add(*jam_windows(...))`.
- eventlog: `AlertJoin` expects JSONL records with `type` (or `kind`) and `body` holding
  `alert.created{alert_id, track_id}` and `track.update{track_id, det_ids}`. Tell WS-D if the
  eventlog shape differs.
- `outbound.py` can import `edith_common.px4.classify.classify` (interfaces §6 table).
- blocking: nothing in D2 (tests use a stub).

## 2026-11-26 · WS-D → lead · PX4 .deb sha256
- `tools/install_px4.sh` has `PX4_DEB_SHA256` empty: the v1.18.0-rc2 release asset digest could
  not be fetched from the sandbox (GitHub API not enabled for this session). Pin it before D15.

## 2026-11-29 · WS-D → WS-A · allowlist the D7 golden PNG
- what: add to `tests/lint/binaries_allowlist.yaml`:
  `- glob: "sim/tests/simd/goldens/*.png"` with `max_kb: 400`.
  The committed golden `sim/tests/simd/goldens/procedural_gt_640x360.png` is 156 KB.
- why: D7 acceptance needs a committed PNG golden; `./edith test lint` (no-binaries) fails on it
  until the glob is added. Regenerate with `EDITH_UPDATE_GOLDENS=1`.
- blocking: lint only.

## 2026-11-29 · WS-D → WS-E · simd matches docs/requests/e.md
- SEI, RTP and sidecar exactly as requested (sim test `test_sei_matches_companion_helper` asserts
  byte equality with `frame_source.build_sei_nal`; the sync tests drive the real `FrameSource`).
- gt_detector: `on_frame(truth, true_meta, now_ms)` per virtual frame, `pump()` from the loop;
  `now_ms` = t0_ms + frame sim ms. Scenario `Clutter` gained optional `id`, `h_m`; `GtDetector`
  gained `min_px_h`, so those YAML keys now validate.
- FrameTruth `cls` is the entity class (`person|vehicle|animal`); teammates are `person` with
  `entity_id` = uid or callsign.

## 2026-12-01 · WS-B (lead-authorized edit) → WS-D · `scenarios/demo_vignette.yaml`
- changed: `gt_detector.min_px_h: 5` (was the default 8). deer-1 is ≈5.7 px tall at detector
  input from D1's leg 2, so the planted false positive was never detected and the deer expects
  (5–8) could not pass. No expect was changed. Please keep or replace with a deer sprite
  height / position change and re-run `lint` bounds.
