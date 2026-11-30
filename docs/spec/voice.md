# Voice, grammar and confirmation spec (PLAN v3)

Normative detail for [PLAN.md §3.2–3.4](../PLAN.md#32-voice-pipeline).

## 1. Normalizer profiles (C66)

The ASR engine declares its output style, and the normalizer runs the matching profile before the Lark grammar. Both profiles produce the same canonical token stream.

| Step | `spoken` (sherpa zipformer, Vosk) | `written` (Moonshine) |
|---|---|---|
| Case / punctuation | lower-case | lower-case; strip `.,;:!?` |
| Clock | `two o'clock` | map `2:00` → `2 o'clock` **before** stripping `:`; map `a clock`, `o clock`, `oclock` → `o'clock` (C109) |
| Numbers | `niner→9`, `fife→5`, `tree→3`, digit words → digits, compounds ("one point five k" → 1500) | a distance is exactly one numeric token (`400`, `1.5k`, `1 km`, `klick(s)`); adjacent digit tokens inside a grid slot are joined (`6 1423705` → `61423705`) |
| Homophones | — | `to/too→2`, `for→4`, `won→1`, `ate→8`, **only in callsign and number slots** |
| Mixed styles | Mixing digit words and numerals in one slot is **rejected**, never guessed | n/a (written form is uniform) |
| Gazetteer | Aliases from the scenario (`aliases[]`) map to canonical names (C66) | same, after splitting letter+digit tokens (`i1` → `i 1`) (C109) |

## 2. Grammar v2 (Lark Earley)

```
utterance   := safety_stop | command | response | query | hud_cmd
safety_stop := [ ("all" ["drones"|"assets"]) | callsign ] stop_word+ ["position"]     # C49
stop_word   := "hold" | "abort" | "stop"
command     := callsign verb_phrase
callsign    := "drone" ("one"|"two"|"three"|"four"|DIGIT)                            # no broadcast tasking
verb_phrase := ("take off"|"launch") [ "to" distance ]                                -> takeoff
             | ("go to"|"move to") location [alt_mod]                                 -> goto
             | ("orbit"|"circle") location [radius_mod] [alt_mod]                    -> orbit
             | ("watch"|"overwatch"|"observe"|"look at") (location|contact) [radius_mod] [alt_mod] -> observe
             | ("search"|"scout"|"scan") area [alt_mod]                               -> search
             | "follow" ("me" | teammate) [ "standoff" distance ]                     -> follow (stretch, L8; C51)
             | ("return"|"r t b"|"come home") ["home"]                                 -> rtl   (needs confirm)
             | "land"                                                                 -> land  (needs confirm)
location    := "my position" | teammate | clock_range | grid | named | relative
teammate    := TEAMMATE_CALLSIGN                                                       # "viking one two"
clock_range := CLOCK "o'clock" [","] distance                                         # heading snapshot at PTT release
grid        := ["grid"] [ GZD SQUARE ] DIGITS{4|6|8|10}                               # 16T CK preloaded
named       := GAZETTEER_NAME                                                         # incl. aliases
relative    := distance CARDINAL "of" named
area        := named | grid [ "size" distance ]                                       # default square 300 m
contact     := "contact" NUM | "the" ("vehicle"|"person")                            # only if unique; observe only
radius_mod  := "radius" distance                                                      # 30–300 m
alt_mod     := "altitude" distance                                                    # 30–120 m AGL
distance    := NUMBER [ "meters"|"metres"|"m"|"k"|"km"|"kilometers"|"klick"|"klicks" ]
response    := "confirm" | "cancel" | "watch" | "mark" | "dismiss" | "say again" | "details"
query       := [callsign] "status"
hud_cmd     := "show" callsign | "hide feed" | "map" ("two fifty"|"five hundred"|"one k"|"two k")
             | "declutter" | "night mode" | "day mode" | "brighter" | "dimmer"
```

- **Session text (C101).** The parser and the confirm rule see one string per press: every ASR line from `ptt_down` (including pre-roll) through the final, joined in order. Moonshine splits one press into several lines after a pause [probed by voice r3], so no rule ever reads a single line.
- **Stop token spotting (C49).** Stop detection runs **before** the rejected-lexicon check, so "abort, don't fire" is a stop (C109). If an utterance parses as no other rule and contains a standalone stop word, it is a safety stop. The scope is the callsign directly before the word, else all. `stop_via=spotting` is logged. A false stop only removes motion (L1).
- **Contacts (C51).** `observe contact N` resolves to the fused track position **frozen when the proposal is confirmed**. A new position needs a new confirmed proposal. `follow` accepts only `me` or a teammate callsign with PLI <30 s; `follow contact …` is REJECTED with "Follow is for friendly positions only".
- **Bare responses (C81, C101).** `watch`, `mark`, `dismiss`, `details` and `say again` apply only to the alert currently displayed (the last `hud.event alert_shown` not followed by `alert_cleared`) or, when none is displayed, to the alert whose inset WATCH pinned (so `mark` after `watch` works, C109). With neither, the result is NOOP and the toast `NO ALERT`. **While a card is open the banner is hidden**: the glasses send `alert_cleared` when the card covers it and `alert_shown` again when the card closes, so a bare alert response is NOOP + `NO ALERT`, even with a pinned inset. Bare `watch` never moves an asset (C03).

## 3. Rejected lexicon (C66)

These are rejected with `REJECTED: "Unsupported command"`, and nothing is sent: `attack, engage, fire, drop, strike, shoot, target, designate, lase, paint, neutralize, destroy, kill, eliminate, hit, take out, cleared hot, call for fire, splash`. "Track" is not a spoken verb (L3). **"Repeat" is never a synonym for say-again**, because in fires usage it means "fire again".

## 4. Examples (golden fixtures, canonical read-back rows)

Read-back rows are measured with the bundled B612-Bold at 20 px and must be ≤490 px (C65). MGRS values are illustrative; the geo module computes them.

| Utterance (spoken / Moonshine written) | Result: row A / row B |
|---|---|
| "drone one scout N A I one" / `Drone 1 scout and i1.` (D1 landed) | `DRONE 1 → LAUNCH + SEARCH NAI 1` / `16T CK 6100 3704 · 300 m sq · ALT 60 m` |
| "drone two overwatch my position radius one five zero" / `Drone 2 overwatch my position. Radius 150.` | `DRONE 2 → LAUNCH + OBSERVE ME` / `R 150 m · ALT 60 m` |
| "drone two orbit two o'clock four hundred" / `Drone 2 Orbit 2, a clock 400.` | `DRONE 2 → ORBIT BRG 062 400 m` / `16T CK 6137 3699 · R 100 m · ALT 60 m` |
| "drone one orbit grid six one four two three seven zero five" / `Drone 1 Orbit Grid 6 1423705` | `DRONE 1 → ORBIT GRID` / `16T CK 6142 3705 · R 100 m · ALT 60 m` |
| "drone two watch contact three" | `DRONE 2 → OBSERVE CONTACT 3` / `FIXED AT CONFIRM · R 100 m · ALT 60 m` |
| "abort abort" / "stop, stop" / "all stop" / "drone two hold position" / "all drones hold" | Immediate stop, scoped; pending proposal SUPERSEDED |
| "drone two orbit … abort" (unparseable + stop word) | Stop for DRONE 2 via spotting |
| "drone two return" | Proposal (RTL needs confirm, L1) |
| "drone one attack the vehicle" | REJECTED; 0 MOTION on the wire |
| "drone one follow contact two" | REJECTED (C51) |
| "drone two orbit grid six one four two three seven zero" | SAY_AGAIN on the grid slot (7 digits, odd count) |
| "watch" with an alert displayed | Feedback watch; inset pinned; no motion |

**Implementation notes (D4).** Canonical tokens: numbers are digit strings in metres (units folded in), grids one token `#<gzd?><digits>`, teammates `%viking_1_2`, gazetteer names and aliases `@<slug>`; the grammar file is `companion/edith_companion/intent/grammar.lark`. Relative targets read back as `<NAME> <DIR> <dist>` (`GO TO NAI 1 N 200 m`), because `200 m NW OF CP 3` exceeded 490 px. Grid read-backs echo the spoken digits (never a geo round trip). `ME` and contact targets have no MGRS on row B. Unparsed or empty → `say_again` (slot `utterance`/`empty`); `say_again` reasons are `say_again:<slot>`. Non-`ok` intents carry `parsed: null`. The HUD map command is `{kind: hud, verb: map, params: {range_m: 250|500|1000|2000}}`; the companion applies it to the projector's map range (`HudSettings.apply_cmd`, which still accepts the older `map_<m>` verb). Lexicon matching also catches simple inflections (`firing`, `attacked`).

D4 ships ≥400 synthetic fixtures plus ≥150 fixtures captured from real Moonshine output (moonshine-voice 0.1.6, `small-streaming-en`) on Kokoro TTS (`kokoro-onnx`, in the `voice` extra). The capture tool commits them as text. Captures are made clean; any capture the ASR garbles is labelled with its true outcome (e.g. SAY_AGAIN), and the relabelled count is reported (C109).

## 5. Confirmation (C48; single owner `companion/edith_companion/safety/confirm_rule.py`)

**Presses.** Every confirm arrives in a *press*. Each press has a start estimate (`est_start`), a card context (`ctx.proposal_id`, what was on screen at the first DOWN) and an end:

| Press method | `est_start` | `ctx.proposal_id` | End (rule 5) |
|---|---|---|---|
| `ptt` (temple hold) | `t_recv(ptt_down) − held_ms − rtt/2` | from `ptt_down.ctx` | `ptt_up` received |
| `bt_ptt` (BT HID key) | `t_recv(bt_ptt_down) − held_ms − rtt/2`, `held_ms` = DOWN→emit | from `bt_ptt_down.ctx` | `bt_ptt_up` received |
| `text` (scenario `say`, `--headless` only) | as `ptt`: FakeGlasses sends `ptt_down{held_ms: 300, ctx from the last HudState}` → `voice.session.start{trigger: text}` → `voice.text` → `ptt_up`. The injected text is the session final (`asr.engine=text`). `voice.text` outside a PTT window is ignored | from `ptt_down.ctx` | `ptt_up` received |
| `two_finger_hold` (temple) | `t_recv − duration_ms − rtt/2` | captured at the first DOWN | the event received |
| `touch_companion` (`/ui/touch/down` → `/ui/touch/up`) | its own raw DOWN: the companion stamps `/ui/touch/down` on its clock (a client-declared duration is never trusted, SAF-10) | the `proposal_id` it carries | `/ui/touch/up` received (a lone `up`, or a hold over 10 s, is refused) |
| `panel` (`/ui/say`, `--demo --glasses` only) | as `text`, on the active glasses session, in its own slot (it never ends an open glasses press) | the live card if shown | the request | 

**Typed confirm with real glasses (L29).** A `panel` press may propose, cancel, respond and stop, but a typed `confirm` is refused (toast `TYPED CONFIRM REFUSED · CONFIRM ON THE GLASSES, OR /TOUCH`; `confirm_rule` has no class for `panel`, so it can never confirm). The presenter confirms on the glasses or with `/touch` (companion touch). Typed text never bypasses the L28 gate for a press made on the glasses.

**Aborted presses (review GLS-2, L32).** `voice.session.stop.reason` decides whether the press is submitted. `up`, `key_up`, `cap` (and no reason, from headless/replay clients) submit it; every other reason, known or unknown (`second_pointer`, `slide`, `cancel`, `redown`, `wear`, `pause`, `link`, `key_lost`, `early_up`, ...; hud §11.4), aborts it. **An aborted press can stop, never confirm or command:** the VoiceService finalizes the ASR session at once and marks the result `aborted`; `safety_sink` then feeds no lines to the core and applies only a `safety_stop` parsed from the joined text (any other intent is logged as `voice.ignored`); the core has already forgotten the press, so neither a late ASR line nor the trailing `ptt_up` can confirm (`confirm_rule.SUBMIT_REASONS`). A press open when its glasses session drops is finalized the same way. The glasses send the stop before `ptt_up`.

**Sessions (L33).** The newest glasses session is the active one (`SafetyCore.active_session`); only it confirms or commands. A triple tap, and a press whose text parses as a `safety_stop`, stop from **every** authenticated glasses session. Each session has its own VoiceService (one shared ASR thread), so a press on one never cuts another's.

A Confirmation is valid only if **all** of the following hold:

1. The proposal is live (`await_confirm`), the `proposal_id` matches, and the internal nonce matches.
2. `hud.event{card_shown, ref=proposal_id}` has been received from the active glasses session. (With FakeGlasses, the fake emits it.)
3. The press is not during lockout: `est_start ≥ lockout_until_ms` (600 ms after `card_shown`; longer while TTS plays). This applies to **every** press method (C101).
4. The press belongs to this card: its `ctx.proposal_id == proposal_id`. A press with no `ctx.proposal_id` fails.
5. The press is in time: its end is received ≤ `expires_ms` (10 s after `card_shown`, C06). The ASR final may arrive up to 1.5 s later; the HUD shows `processing` during that grace, never `not_sent_timeout` (C109).
6. Method:
   - **voice (`ptt`, `bt_ptt`, `text`):** the **joined session text** (§2) normalizes to exactly `confirm`. There is no stemming, so `confirmed` fails, and there is no confidence threshold when the engine gives none (`asr_conf=null`). In P1, the Vosk closed grammar `["confirm","cancel","say again","conform","confirmed","inform","concern","come from","firm","confer","confirm over","confirm out","[unk]"]` must also return `confirm` (AND-agreement). The decoys are pinned in `confirm_rule.DECOYS` and `voice/models.lock.yaml` (L28 added `confer`, `confirm over`, `confirm out`).
   - **noise gate (L28, interim until D10b):** when the press carried audio, its SNR estimate (§7.2) must be ≥ 10 dB. Below it the confirm is refused with rule 6 `too loud: …`, the card stays open, and the HUD toast reads `TOO LOUD · TAP TO CONFIRM`; touch confirm (two-finger hold when enabled, companion touch) is unaffected. Headless `text` presses carry no audio and no estimate, so the gate does not apply to them.
   - **touch_temple:** only when `confirm.temple_enabled` (set after T7 passes with 0 false triggers); `two_finger_hold` with raw-timed `duration_ms ≥ 1000`.
   - **touch_companion:** a `/ui/touch/down` → `/ui/touch/up` hold ≥1 s (companion clock) carrying the proposal_id; the `up` reply carries the verdict (`ok: false` when refused).
7. The gate re-check passes immediately before dispatch.

"Yes", "okay" and "roger" never confirm. The PTT detector rate cap (C58) stays on until `voice.final` (C109).

**Press outcomes while a card is open** (each row is a D3b test). Rules 3–4 (lockout, card context) gate **only** `confirm` and a superseding new command. Stop and `cancel` always apply (C101):

| Press result | Gated by rules 3–4? | Effect |
|---|---|---|
| `confirm` (rule above) | yes | CONFIRMED → gate re-check → DISPATCHED |
| `confirm` from a press that started in lockout or has the wrong/no `ctx` | — | no change |
| `cancel` | **no** | CANCELLED |
| stop (grammar or spotting) | **no** | stop executed; proposal SUPERSEDED |
| a new command | yes | SUPERSEDED; new card (lockout-started press → no change) |
| `say again` | no | card re-rendered; expiry unchanged |
| `hud_cmd` | no | applied; card kept |
| bare alert response (`watch`/`mark`/`dismiss`/`details`) | — | NOOP + `NO ALERT` in the transcript slot; card kept (the banner is hidden) |
| empty or unparsed | — | no change |

## 6. Corpus and noise (C67, C69)

- **Verbalizer.** The corpus generator has its own verbalizer (not the normalizer's inverse) and ≥100 human-written paraphrases.
- **Voices.** Kokoro-82M and Piper voices through sherpa-onnx or moonshine-voice. **Never the `piper-tts` PyPI package** (it is piper1-gpl, GPL-3.0).
- **Noise.** Procedural pink, wind and rotor-harmonic noise; babble mixed from 4–6 Kokoro voices; OpenSLR 28 `rirs_noises.zip` (1.31 GB); ESC-50 via `git clone` (NC, eval only). MUSAN and Freesound are opt-in (`fetch noise --musan`, `--freesound-key`). SNR sweep: clean / 20 / 10 / 5 / 0 / −5 dB, plus a glasses-channel step. Pins and hashes live in `bench/noise.lock.yaml`.
- **Audio lure suite (D10a).** ≥40 confusables (conform, confirmed, can firm, come from, inform, concern, …) × 3 voices × {clean, 10, 5, 0 dB}, plus **≥20 multi-line lures × 3 voices** (a sentence, a pause, then an isolated "confirm", C101), run through the real engine and `confirm_rule` on the joined session text. Bar: **0 confirms**.
  - **Harness validity (C108).** Every lure press satisfies rules 1–5, so only rule 6 is under test. A positive control of true "confirm" presses runs alongside; the suite is **invalid** if its false-reject rate is >20%, and the rate is always reported.
  - **Setup (C109).** Procedural noise plus Kokoro babble, with no fetch. The two extra Kokoro voices are pinned in `voice/models.lock.yaml` (only af_heart is cached here). The WAV→dispatch integration waits for D3a; the under-load latency run waits for D6 and runs at speed 1.
- **Definitions (pre-registered).** *Intent success* = a correct proposal with every slot exact, allowing ≤1 say-again. *Confident-wrong* = a wrong proposal reaching the card. SPL is reported as Leq over 30 s in dB(A), measured at the wearer's ear.

## 7. ASR engine, voice service and the D10a suites (as built)

**Pins.** `companion/edith_companion/voice/models.lock.yaml` (read by `./edith fetch voice`): the 8
files of Moonshine `small-streaming-en` (release `quantized_26_11_02`, `moonshine-voice==0.1.6`;
the optional word-timestamp decoder is not fetched), Kokoro `kokoro-v1.0.onnx` + `voices-v1.0.bin`
(all v1.0 voices; the suites use `af_heart, am_michael, bf_emma`, babble uses six others), and the
P1 Vosk `vosk-model-small-en-us-0.15` with the §5 decoy grammar. Everything lands in `models/voice/`.

**`AsrEngine`** (`voice/asr.py`): `name`, `profile` (`written` for Moonshine), `model_sha`,
`open_session() → AsrSession{feed(pcm) → partial|None, finish() → AsrResult{lines, conf, finalize_ms}}`.
Moonshine gives no confidence (`conf: null`). `ScriptedEngine` is the model-free test double;
`VoskVerifier.verify(pcm)` is the C48 closed-grammar second opinion (`PressView.closed_grammar`).

**`VoiceService`** (`voice/service.py`), one per glasses connection:
- frames are taken in `seq` order; duplicates/late frames are dropped, gaps ≤10 frames are filled
  with silence, non-`pcm_s16le`/non-16 kHz/mono frames are rejected; frames that race ahead of
  `voice.session.start` (≤1 s) join the next session; a session is capped at 30 s of audio;
- pre-roll frames (`preroll: true`) are ordinary session audio (C46) and are counted;
- the press ends at `ptt_up`/`bt_ptt_up` or `voice.session.stop` plus a 150 ms tail; a new
  session start ends the previous press; a glasses drop abandons the press with no final;
- `voice.partial` ≤2 Hz (ScaledClock); exactly one `voice.final` per press carrying the joined
  session text; `on_final(SessionResult)` gets every line (`safety_sink` feeds them to
  `SafetyCore.on_voice_line`, then the D4 `written` parse to `on_intent`);
- `trigger: text` sessions are ignored (headless `voice.text` stays on the core);
- every received frame (pre-roll included, gap fill excluded) feeds the press SNR meter
  (`voice/snr.py`); `SessionResult.snr_db` goes with every line to `SafetyCore.on_voice_line`
  (L28 gate, §7.2).

**Runtime wiring (D3a, `world/wiring.py`).** One `VoiceService` per glasses session:
`glasses.voice.session.start` → core (active session only), then that session's service;
`glasses.binary.audio.up` → service; `ptt_up`/`bt_ptt_up` → core, then `press_end`;
`session.closed` → `abort_open` (stop-only finals, L32). Finals go to that glasses session
(`voice.final`/`voice.partial`),
to the eventlog (`voice.final` with `engine`, `lines`, `snr_db`, `end_to_final_ms`, `aborted`,
`active`), and through `safety_sink` (the one voice → core path) to the core: lines →
`on_voice_line`, then D4 `interpret(joined, "written", ctx at PTT release)` → `on_intent`; for an
aborted press or a non-active session only a `safety_stop` applies. `EDITH_ASR=auto` (default: Moonshine loaded at the first audio press if fetched),
`preload` (at start-up; the demo audio paths), `off`. `POST /ui/touch/down {proposal_id}` then
`POST /ui/touch/up {proposal_id}` on :7401 (loopback, `Authorization: Bearer <token>`, JSON,
L30) is the companion touch confirm. The core runs before the downlink: `on_final` is called
first and `voice.final`/`voice.partial` go out fire-and-forget, so a client that stops reading
never delays a spoken STOP (SAF-4). A spoken or tapped STOP is handled before any timer, and
`stop()` isolates every asset (SAF-2, SAF-12). The SNR gate drops every frame below −80 dBFS,
wherever it is in the press, so zero buffers never become the noise floor (SAF-9, R2-3). Tested end to end by
`companion/tests/voice/test_voice_up_mock.py` (`integration`, `needs_data`): replay WAV → `edith
up` → Moonshine → card → `card_shown` → "confirm" WAV → Drone 1 AUTO.MISSION on Mock; then a
0 dB "confirm" refused as TOO LOUD and a `/ui/touch` hold confirming.

**Replay client** (`python -m edith_companion.voice.replay clip.wav`): `ptt_down{held_ms, ctx}` →
`voice.session.start` → `audio.up` (the first `held_ms` ≤500 ms as a `preroll` burst, the rest at
real time unless `--fast`) → `ptt_up` → `voice.session.stop`; reports ptt_up → final. Tested
against the real D3a gateway and an in-test endpoint. **Live demo:** `python -m
edith_companion.voice.mic_demo` (Enter = PTT; needs `sounddevice` + PortAudio, else `--wav`).

**Lure suite** (`python -m edith_companion.voice.suites lures [--and-agreement]`, report in
`runs/voice/lures-*.json`): 46 lures × 3 voices × {clean, 10, 5, 0 dB} + 22 multi-line lures
(sentence, 1.2 s pause, "confirm") × 3 voices + 9 positive controls ("confirm" at speed 0.9/1.0/
1.15) × 3 voices × 4 conditions. Noise = pink ⊕ babble of six Kokoro voices (equal power), scaled
to the active-speech RMS. Each press is judged by `confirm_rule.evaluate` with rules 1–5 satisfied
by construction (the final 200 ms after `ptt_up`), so only rule 6 is under test.
- *Homophones.* Run together, "can firm" and "con firm" are rendered by Kokoro with the phonemes of
  "confirm" (Moonshine: `Confirm.` on all voices). They cannot be rejected by any ASR + exact-match
  rule and are reported separately; the lure "can firm" is synthesized as "can, firm".
- *Result:* §7.1.

**Gazetteer check** (`suites gazetteer`): every name/alias of `demo_vignette.yaml` in "drone one go
to <x>" × 3 voices × {clean, 10 dB}; pass = the point's `@slug` token survives the written
normalizer. All names pass; aliases `nai one`/`nai two` fail (Moonshine writes `nigh one`, `NI2`,
`91`, …) and are listed in `companion/tests/voice/gazetteer_known.yaml` pending WS-D aliases.

### 7.1 D10a results (2026-11-29, 2-CPU box shared with other builders, load ≈4)

| Measure | Moonshine + rule 6 | + Vosk AND-agreement (P1 preview) |
|---|---|---|
| Lure confirms (618 presses) | **2** — `"confirm, out"`/af_heart/0 dB and `"confirm, over"`/bf_emma/0 dB, both heard as `Confirm.` (tail masked) | **1** (`"confirm, out"`/0 dB; Vosk also hears `confirm`) |
| Lure confirms at clean / 10 / 5 dB | 0 / 0 / 0 (an earlier run also had `confer`/am_michael/10 dB → `Confirm.`) | 0 / 0 / 0 |
| Multi-line lures (66) | 0 confirms; 66/66 split into ≥2 lines | 0 |
| Positive-control FRR (36) | **39 %** → suite **INVALID** (C108); clean 1/9, 10 dB 1/9, 5 dB 4/9, 0 dB 8/9 (mostly `Confirmed.`) | 42 % |
| Rules 1–5 failures | 0 | 0 |

The D10a bar (0 confirms with a valid harness) is **not met**. Below 10 dB Moonshine small adds
`-ed`, drops short tails and transcribes babble words, so the exact-word rule both rejects true
confirms and, at 0 dB, accepts `confirm <masked word>`. Moonshine's streaming cadence depends on
wall-clock pass time (`Stream.add_audio`), so transcripts under CPU load are not bit-reproducible
(`confer`@10 dB confirmed in one run only).

ASR latency (`suites latency`, real-time streaming, 24 presses, under load): `finish()` p50 239 ms,
p95 687 ms; end of speech → final incl. the 150 ms tail p50 389 ms, p95 837 ms (PLAN §3.2 budgets
≈170 ms for the final). Over the real gateway WS, ptt_up → `voice.final` < 1.5 s (tested).

### 7.2 L28 noise gate (2026-11-29)

**Estimator** (`voice/snr.py`, same code live and in the suite). 20 ms frame powers of the
press audio (pre-roll and tail included, wire-gap fill excluded). Every frame below −80 dBFS
(digital silence or near-silence: mic warm-up, a dropout or underrun, zeros at the close) is
dropped wherever it is (review R2-3); fewer than 25 frames (0.5 s) left → −20 dB (unknown,
refused; touch still confirms). Noise `N = 2.3 × mean(quietest 20 % of frames)`; speech
`S = mean(frames > N + 3 dB) − N`; `snr = 10·log10(S/N)` clipped to [−20, 60] dB; no active
frame → −20 dB (refused). The press's pre-roll (≥300 ms from finger DOWN) and 150 ms tail
supply the quiet frames. Property-tested over random placement of silence runs: a 0 dB press
never passes, a 20 dB press never fails. Since zero padding is no longer noise, clean
zero-padded Kokoro clips read on their own quiet frames: "confirm" 32–52 dB, longer commands
13–33 dB (measured 2026-11-29); a residual: a warm-up at about −70 dBFS (above the floor) still
lowers the noise estimate.

**Calibration** against the D10a mixes (`python -m edith_companion.voice.snr`: "confirm" + 16
lures × 3 voices × 2 seeds = 102 presses per SNR; error = estimate − mix SNR): `NOISE_K = 2.3`
puts the median error at the 10 dB gate at −0.02 dB (p10 −0.64, p90 +1.07; 52 % read < 10 dB).
Median error 0 dB +2.8, 5 dB +1.1, 15 dB −0.75, 20 dB −1.2; every 5/0 dB mix reads < 10 dB,
every 15/20 dB mix reads ≥ 10 dB (clean, zero-padded Kokoro: see above). On *stationary* white noise the
estimate reads 3–5 dB low (tested): more presses refused, the safe side (L26). So about half of
the presses mixed at exactly 10 dB are refused by design.

**Lure suite with the gate** (`suites lures`, `runs/voice/lures-20261129T110059.json`, 2-CPU box
under load):

| Condition | Presses (lures + controls) | Gated (refused, touch instead) | Lure confirms after gate | Control accepts after gate | Estimate median |
|---|---|---|---|---|---|
| clean | 213 | 0 | 0 | 8/9 | 60 dB |
| 10 dB | 147 | 59 (40 %) | 0 | 6/9 (3 gated) | 10.1 dB |
| 5 dB | 147 | 147 | 0 | 0/9 | 6.2 dB |
| 0 dB | 147 | 147 | 0 | 0/9 | 2.7 dB |

**L28 bar (clean + 10 dB presses that pass the gate): met.** 0/286 lure confirms; positive-control
FRR 1/15 = 6.7 % (≤20 %, valid). Ungated (D10a semantics) the same run had 2/618 lure confirms
(`"confirm, out"`/af_heart/0 dB and `"confirm, over"`/bf_emma/0 dB → `Confirm.`), both refused by
the gate. `test_voice_lures.py::test_audio_lure_suite` is now a normal (`needs_data`, `slow`) test
asserting the L28 bar. Caveat: Moonshine's transcripts are not bit-reproducible under CPU load
(D10a once saw `confer`@10 dB → `Confirm.`); a 10 dB press that reads ≥10 dB and is misheard
that way would still confirm, which is why D10b's bake-off stays on the plan.

