# WS-B requests

## 2026-11-29 · WS-B → WS-A · `edith-tools` runtime deps
- what: add `aiohttp` (and `pyyaml`, already in the root) to `tools/pyproject.toml` dependencies;
  `tools/edith_tools/fake_glasses.py` and the supervisor use them. Also `pymavlink`, `aiohttp`,
  `pyyaml` in `companion/pyproject.toml` are declared only at the root today.
- why: they resolve through the workspace root now, but a standalone tools/companion install would miss them.
- blocking: no.

## 2026-11-29 · WS-B → WS-D · classifier table: fence read-back messages
- what: `edith_common.px4.classify` returns `None` for `MISSION_REQUEST_LIST`,
  `MISSION_REQUEST_INT` and `MISSION_ACK` of `MISSION_TYPE_FENCE`. The adapter sends these for
  the D3a fence read-back (C90). `assets/outbound.py` classifies them CONFIG (disarmed only) on
  top of the shared table; please add them to the shared table so the linkshaper wire log
  shows CONFIG, not an unclassified message.
- blocking: no.

## 2026-11-29 · WS-B → WS-D · eventlog shape for `AlertJoin`
- `runs/<ts>/events.jsonl` records are flat: `{"t_ms", "kind": "alert.created", "alert_id",
  "track_id", ...}` and `{"t_ms", "kind": "track.update", "track_id", "det_ids": [...]}`.
  `AlertJoin._kind_body` already handles this (`kind`, body = the record). Readers:
  `edith_companion.eventlog.read_events` / `EventTail` (partial last line tolerated).

## 2026-11-29 · WS-B → WS-C · AssetAdapter seam for the safety core (D3b → D6)
- Dispatch: `adapter.dispatch(proposal_id, confirmation.ts_ms)` then
  `adapter.start(proposal_id, [step.model_dump() ...])` (cancellable task) or
  `await adapter.execute(...)`. Step params: takeoff `alt_agl_m`; goto `lat, lon, alt_agl_m`;
  orbit/observe `lat, lon, radius_m, alt_agl_m`; search `polygon: [[lat, lon]…], alt_agl_m,
  overlap?`. One `Execution` per step (plus `arm`) on bus topic `asset.execution`.
- Stop: `await adapter.hold(stop_id=, ts_ms=)` cancels tasks/retries first (I7), records the
  stop in the gate (older confirmations die), sends the SAFE hold; returns `None` (nothing
  sent, nothing queued) when the link is `lost` → put it in `SafetyStop.not_sent`.
- Link: bus `asset.link {asset_id, state, prev, t_ms}`; `adapter.link.state(adapter.now_s())`.
- Gateway inbound: bus `glasses.<type>` dicts `{session_id, role, type, src, seq, ts_ms,
  t_recv_ms, rtt_ms, body}`; text finals on `voice.final {session_id, text, conf: None,
  engine: "text", t_recv_ms}` (only inside a PTT window with injection on). `session.closed`
  for I4. The world projector seam is `World.hud_proposal` / `World.hud_alert` (projected dicts)
  until WS-H's projector replaces `MinimalHudProjector`.
- blocking: D6 wiring.

## 2026-12-01 · WS-B → WS-D/WS-E · deer-1 is never detectable in demo_vignette
- what: gt_detector never emits a detection for `deer-1`: its FrameTruth bbox is ≈0.013 of the
  frame height (≈9.5 px at 720 p → ≈5.7 px at detector input) against `min_px_h: 8`, so the
  planted false positive never becomes a track, and the D6 expects 5–8 (deer alert, dismiss,
  no re-alert, CoT retraction) cannot pass (the `dism` event never fires). VIKING 1-2 and veh-7
  are detected fine. Fix in the scenario/sprite (deer height) or `min_px_h`, or move deer-1
  closer to leg 2.
- blocking: D6 "every expect passes".

## 2026-11-29 · WS-B (integration) → WS-B (fake_glasses owner) · `FakeGlasses.send_binary`
- what: a public `send_binary(header, payload)` (and `enqueue(type, body)`) on FakeGlasses.
- why: `supervisor/demo.py::AudioPresser` (`--demo --mic/--wav`) sends `audio.up` over the
  FakeGlasses socket through the private `_ws`/`_enqueue` to keep the press on the same session.
- blocking: no.

## 2026-11-29 · WS-B (integration) → WS-A · optional `sounddevice` in the `voice` extra
- what: consider `sounddevice` (MIT; needs system PortAudio) in the `voice` extra.
- why: `./edith up --demo --mic` and `voice.mic_demo` print `uv pip install sounddevice` today.
- blocking: no.
