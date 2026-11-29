# Walkthrough: voice, intent and the safety core (D4, D10a, D3b)

The path from a press to a drone command, and where each rule lives. Specs:
[voice.md](../spec/voice.md) (normalizer, grammar, confirm rule, ASR, L28) and
[PLAN §3.4](../PLAN.md#34-safety-state-machine) (gate, proposal FSM, invariants I1–I8).

```bash
uv run pytest companion/tests/intent companion/tests/safety -q     # grammar, resolver, confirm rule, FSM, I1–I8 properties
uv run pytest companion/tests/voice -q                             # VoiceService, SNR gate, replay; model tests skip without ./edith fetch voice
./edith fetch voice                                                # Moonshine + Kokoro + Vosk (~540 MB, gitignored)
uv run python -m edith_companion.voice.mic_demo --wav clip.wav     # WAV (or mic) -> Moonshine -> parse, printed as the HUD sees it
uv run python -m edith_companion.voice.suites lures                # the L28 audio lure suite -> runs/voice/lures-<ts>.json (slow)
```

## The path

1. **Glasses → gateway.** PTT sends `voice.session.start`, `audio.up` frames (with pre-roll) and
   `voice.session.stop`; the gateway publishes them on the bus (`companion/edith_companion/gateway/`).
2. **ASR.** `voice/service.py` `VoiceService` runs one Moonshine session per press on a worker
   thread (`voice/asr.py`) and emits `voice.partial` and exactly one `voice.final`. `voice/snr.py`
   estimates the press SNR for the L28 gate.
3. **Intent.** `intent/normalize.py` (profiles `spoken` / `written`; Moonshine text is
   `written`) → `intent/parser.py` (Lark grammar `grammar.lark`, stop spotting, rejected lexicon)
   → `intent/resolver.py` (scenario gazetteer, asset, steps, read-back rows) → `CommandIntent`.
4. **Safety core** (`safety/`). `core.py` `SafetyCore` turns an intent into a proposal, runs the
   gate (`gate.py`, again right before dispatch), shows the read-back card, and dispatches only
   when `confirm_rule.py` (the one home of the confirm predicate) accepts a confirm press after the
   lockout and before expiry. Stops (voice "abort abort", triple tap, HOLD ALL) never wait.
   `monitor.py` checks I1–I8 at run time.
5. **Wire.** `assets/outbound.py` calls `core.authorize_motion` before every MOTION message
   (classified by `edith_common.px4.classify`). `world/wiring.py` connects all of this in the
   companion.

## Rules worth knowing

- Text never confirms a drone command for a press made on the glasses: typed `voice.text` exists
  only in `--headless`, and in `--demo --glasses` a typed "confirm" is refused (L29).
- Voice confirm is refused when the press SNR is under 10 dB (L28, interim until Om confirms
  the threshold; [BACKLOG](../BACKLOG.md) #2). The card then says `TOO LOUD · TAP TO CONFIRM`.
- "confirmed", "confirm, over", "confer" never confirm (decoy list, voice §5).
- The audio lure suite (`companion/tests/voice/test_voice_lures.py`) is `slow` + `needs_data`, so
  no `./edith test` tier runs it yet ([BACKLOG](../BACKLOG.md) #3). Run it with
  `uv run pytest -m "slow or needs_data" companion/tests/voice` after `./edith fetch voice`.
