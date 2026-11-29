# WS-C requests

## 2026-11-27 · WS-C (D4) · to WS-A · `CommandIntent.parsed` nullable
- what: allow `parsed: null` (or document a placeholder) when `result` is `say_again`/`rejected`.
- why: the schema requires `parsed`, so D4 emits a placeholder `{kind: command, params: {}}` for
  unparsed/rejected utterances. Consumers must read `result` first.
- also: `Parsed.params` has no slot for the HUD `map` range; D4 encodes it in the verb
  (`map_250|map_500|map_1000|map_2000`). A `params.range_m` field would be cleaner.
- blocking: no (workaround in place).

## 2026-11-27 · WS-C (D4) · to WS-D · gazetteer aliases in `scenarios/demo_vignette.yaml`
- what: give each point the `aliases[]` used in `companion/tests/intent/fixtures/scenario_fixture.yaml`
  (NAI 1: `n a i one, nai one, nay one, and i one, an i one, and eye one, n i one, named area one,
  NAI-1, and I-1, nye one, n a i i one`; NAI 2 likewise; CP 3: `checkpoint three, check point three, c p three,
  see p three, CP-3`). Moonshine writes "NAI one" as `and i1` (C66). Points: NAI 1 (0, 250,
  area 300), NAI 2 (380, −120, area 300), CP 3 (0, 0).
- why: D4 resolves named points only through the gazetteer; `test_intent_vignette.py` also runs
  against the real file once it exists and asserts every tasking `say` → its `cmd` (C87).
- note: `cmd.steps` assume D1/D2 are landed at their first tasking (C09 compose).

## 2026-11-27 · WS-C (D4) · to WS-C D10a · voice model lock rows
- what: move these rows into `companion/edith_companion/voice/models.lock.yaml` (D10a owns it);
  D4 keeps an interim copy at `companion/tests/intent/capture.lock.yaml`.
  - kokoro-onnx model `kokoro-v1.0.onnx` (fp32; the int8 file is ~2.5x slower on 2 CPUs)
    https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx
    sha256 `7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5`
  - `voices-v1.0.bin` (same release)
    sha256 `bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d`
  - voices used: af_heart, am_michael, bf_emma; Moonshine 0.1.6 `small-streaming-en`.

## 2026-11-27 · WS-C (D4) · to WS-H · banner row 2 strings and font path
- what: D4's row-2 width test uses representative templates (`DRONE 2 · UNKNOWN · 12 s`, link/battery/
  task/TAK variants) plus the `+N` queue (text + 2 × 20 px glyphs) ≤400 px. Please share the real
  `Alert.row2` templates so the test can sweep them, and bundle `B612-Bold.ttf` under
  `glasses/hud-core/` (D4 finds it via `EDITH_B612_TTF`, then `glasses/**`, then `models/fonts/`).

## 2026-11-29 · WS-C (D3b safety) → WS-B (D3a runtime) · wiring contract
- what: wire `edith_companion.safety.SafetyCore(adapter, clock, emit, world=..., resolver=...)`
  (API in `safety/__init__.py`). Required: (1) the outbound classifier calls
  `core.authorize_motion(asset_id, proposal_id)` before EVERY MOTION send; (2) the adapter
  implements `safety.ports.AssetPort` non-blocking (returns `Execution` "sent"; later lifecycle via
  `core.on_execution`), with `cancel_tasks(asset)` cancelling follow re-issue/retries/pending
  uploads; (3) feed every ASR `voice.final` line via `core.on_voice_line` (the intent text alone
  never confirms) and `voice.session.start` via `core.on_voice_session` (binds the session to the
  open press); (4) feed outbound records to `InvariantMonitor.feed("outbound", ...)` and persist
  every `emit` kind to the eventlog (I5); (5) call `on_glasses_connect/disconnect`, `on_rtt`.
- why: D3b keeps the confirm predicate and FSM in one place (C85); I1/I7 are enforced at the wire.
- blocking: D3a integration, D6, D10a WAV→dispatch.

## 2026-11-29 · WS-C (D3b) → WS-H (alerts/hud) · emissions to consume
- `feedback` (Feedback; gesture dismisses are emitted only after the 3 s undo window),
  `toast`, `undo`, `card.rerender`, `hud_cmd`; `core.hud_proposal()` gives `HudState.proposal`.
  Call `core.on_warning(alert_id)` when a WARNING is raised (invalidates the card).

## 2026-11-29 · WS-C (D10a voice) → WS-B (D3a/D6 runtime) · wire the VoiceService
- what: the gateway already publishes `glasses.binary.audio.up` (PTT window only) and the
  `glasses.voice.session.*` / `glasses.input.event` records; ASR is not consumed yet. Add, e.g. in
  `world/wiring.py` (exact reference, runs against the real Gateway:
  `companion/tests/voice/test_voice_gateway.py::wire`):
  `svc = VoiceService(MoonshineEngine(), emit=lambda k, b: gateway.broadcast(k, b), clock=clock,
  on_final=safety_sink(core, parse_ctx))` (`edith_companion.voice.service`; one engine per process,
  load ≈1 s, ~0.5 GB RSS), then subscribe (sync, non-blocking calls; ASR runs on one worker thread):
  `glasses.voice.session.start` → `svc.start_session(r["body"])` (after `core.on_voice_session`);
  `glasses.binary.audio.up` → `svc.audio_frame(r["header"], r["payload"])`;
  `glasses.input.event` ptt_up|bt_ptt_up → `core.on_input(...)` **then** `svc.press_end()`;
  `glasses.voice.session.stop` → `svc.stop_session(r["body"])`; `session.closed` → `svc.reset()`.
  `emit` gets `voice.partial` (≤2 Hz) and exactly one `voice.final` per press (joined session
  text, `conf: null`). `safety_sink` feeds every ASR line to `core.on_voice_line`, then
  `interpret(joined, "written", parse_ctx())` → `core.on_intent`; give it a `parse_ctx` callable
  returning a `ParseContext` with the scenario gazetteer + heading snapshot at PTT release. Note the
  profile: Moonshine text is `written` (the `_on_final` fallback in `__main__` parses `spoken`).
  `trigger: text` sessions are ignored by the service (headless `voice.text` stays on the core).
- then: the D10a Mock integration (`python -m edith_companion.voice.replay` vs `./edith up
  --headless` + Mock) and the under-load latency run (D6, speed 1) are mine once this lands.
- blocking: D10a Mock integration, D11 CONFIRM-WAV integration.

## 2026-11-29 · WS-C (D10a) → WS-D · scenario gazetteer aliases Moonshine actually writes
- what: in `scenarios/demo_vignette.yaml` add aliases (names themselves pass the D10a check):
  NAI 1: `nigh one`, `nye one`, `ni one`, `and i one`, `n a i one`; NAI 2: `nigh two`, `night two`,
  `ni two`, `nye two`, `n a i two`. Do **not** add digit forms Moonshine also writes (`91`, `9 2`) —
  they collide with numbers.
- why: the spoken alias `nai one`/`nai two` fails the Moonshine round trip on all 3 voices
  (Kokoro says "nigh"; Moonshine writes `nigh one`, `NI2`, `night 2`, `91`, `9 too`). Listed in
  `companion/tests/voice/gazetteer_known.yaml`; the test fails if a listed alias starts passing,
  so unlist them with the scenario change.
- blocking: no.

## 2026-11-29 · WS-C (D10a) → lead / council · D10a lure bar (decision needed)
- what: the audio lure suite does not meet its bar. Moonshine + `confirm_rule`: 2/618 lure
  confirms, both at 0 dB (`"confirm, over"`, `"confirm, out"` heard as `Confirm.`), and the
  positive-control FRR is 39 % (clean 11 %, 10 dB 11 %, 5 dB 44 %, 0 dB 89 %), so by C108 the
  suite is INVALID. The P1 Vosk AND-agreement (prototyped: `suites lures --and-agreement`) leaves 1
  confirm and FRR 42 %. Details: voice §7.1, `runs/voice/lures-*.json`.
- options: (a) keep the bar and treat 5/0 dB as out of Moonshine-small's envelope (bar on clean +
  10 dB: 0/342 lure confirms in the final run but 1/342 (`confer`) in the first, FRR 11 %); (b) bring the sherpa-onnx zipformer + hotwords
  bake-off (D10b) forward; (c) add `confer` and `confirm over|out` to the Vosk decoy list (C48)
  and require AND-agreement; (d) a noise gate: refuse voice confirm when the press SNR estimate is
  <5 dB and ask for touch confirm. "Confirm, over/out" carry confirm intent, so these two are a
  strictness miss, not a wrong-intent motion; `confer`@10 dB (seen once) is the real hazard class.
- meanwhile: `test_voice_lures.py::test_audio_lure_suite` is `xfail(strict=True)` with this
  reason, so it turns red the day the bar is met.
- blocking: D10a sign-off.

## 2026-11-29 · WS-C (D10a/L28) · status — wiring done, L28 bar met
- D10a → D3a wiring landed (`world/wiring.py`, WS-B+C integration build): Moonshine `written`
  presses reach SafetyCore through the real gateway; `test_voice_up_mock.py` (WAV → `edith up` →
  Mock AUTO.MISSION) passes. The D10a Mock integration and the CONFIRM-WAV path are covered.
- L28 implemented (voice §5, §7.2): press SNR gate at 10 dB (`TOO LOUD · TAP TO CONFIRM`),
  decoys `confer`, `confirm over`, `confirm out` added. L28 bar on clean + 10 dB gated presses:
  0/286 lure confirms, control FRR 6.7 % → met; the lure test is no longer xfail.
- still open for WS-D: the NAI aliases above (Moonshine writes `NI-1`, `and I-1`, `nigh one`;
  the integration test adds them to a temp copy of the vignette).
- open for Om/council: confirm the gate threshold/estimator (it refuses ~half of presses at
  exactly 10 dB, and reads 3–5 dB low on stationary noise).
