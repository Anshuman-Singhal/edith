# Walkthrough: companion runtime, `edith up` and the live demo (Presenter guide)

```bash
# 1. adapter contract suite vs MockVehicle at 10x (arm→takeoff→goto→orbit→search→hold→rtl→land,
#    landed+search, landed+orbit, DLL case) — ~25 s wall
./edith test contract -k contract_mock
# 2. gateway, FakeGlasses, classifier, link monitor, fence read-back, supervisor rules
uv run pytest companion/tests/gateway companion/tests/assets companion/tests/test_runtime_core.py tools/tests/b -q
# 3. supervisor: refusals and a skeleton run (Mock + linkshaper + companion, /healthz, runs/<ts>/)
./edith up --help                                       # every flag, one line each
./edith up --emulator sbs --speed 4                     # exit 2: refused (C94)
./edith up --headless --speed 4 --dry-run               # prints the process plan
./edith up --headless --speed 4 --n-assets 2 --duration 20
curl -s localhost:7401/healthz                          # while it runs
# 4. the headless vignette: FakeGlasses says/confirms over the real WS, SafetyCore dispatches,
#    Mock flies, linkshaper jams D2, triple-tap holds both (~100 s wall)
./edith up --headless --scenario scenarios/demo_vignette.yaml --assets mock --detector gt --speed 4
jq -c 'select(.kind|test("safety.proposal.transition|safety.safety_stop|asset.mode|asset.link"))' runs/<ts>/events.jsonl
jq '{cpu_peak_pct, cpu_p95_pct, latencies_ms}' runs/<ts>/summary.json
```

D6: the vignette runs end to end in ~100 s wall with **19/19 expects** (vignette
`gt_detector.min_px_h: 5` so the deer is detectable); `./edith test e2e` runs it. `summary.json`
reports CPU peak and p95 and the loop latencies (`final_to_outcome`, `proposal_to_card_shown`,
`confirm_to_dispatch`, ScaledClock ms). The peak-CPU < 170 % gate is enforced only with
`EDITH_STRICT_CPU=1` (the 2-CPU reference box); shared CI runners just report it.

**What `edith up` guarantees.** Every run gets a fresh random token (printed in the `healthy`
line, written to `runs/<ts>/token`, mode 600; `--token T` to keep one) and a new run dir: a
`--run-dir` that already holds a run is refused, and so is a run whose ports are already taken
(`port(s) already in use: tcp/7400 (ws) … --port-base 100`), so a stale `edith up` is never
mistaken for this one. With a scenario, its `vehicle_profile` + `profile_overrides`
(`runs/<ts>/profile.yaml`), origin, seed and spawn points go to every Mock and the companion,
so `demo_live`'s `COM_DL_LOSS_T: 8` is what flies. If a child (companion, Mock, router) exits
mid-run, the run stops within a second with `edith up: companion exited (code N); last lines of
…companion.log` and exits 1. Ctrl-C, SIGTERM and closing the terminal stop every child; on
Linux children also die if the supervisor is killed. `--emulator sbs|mono` starts the desktop
HUD emulator (`./edith hud emulator`, Gradle) against the run. `--detector yolox` makes the
companion run tiled YOLOX-Tiny on the RTP video instead of reading simd's ground-truth
detections (refused up front if `models/yolox_tiny.onnx` is missing: `./edith fetch models`).
Not wired yet, refused with a message: a non-dry-run `--assets px4` (D15).

## Presenter guide

Every mode runs Mock drones at speed 1 with the vignette scenario and prints one live panel:
read-back cards (boxed), `proposal … -> …` transitions, `heard: '<text>' (<engine>, press SNR
<n> dB)` for every press, `voice: PROPOSED|SAY_AGAIN|NOOP|…`, toasts, alerts, safety stops, link
and mode changes, `GLASSES CONNECTED / DISCONNECTED / REFUSED`, and a `[status]` line: every
drone, `TAK`, `glasses <role>|none`, `asr ok|off|FAILED|-` and, when it happens,
`COMPANION NOT ANSWERING` or `!! COMPANION DOWN: <why>`. Startup takes ~10 s and ends at a
`say>` prompt. A mistyped line never ends the demo: it prints `usage: …`, `unknown command …`
(with the command list) or `command failed: …` and the prompt comes back; `/help` lists the
commands. `/quit` (or Ctrl-C, or Ctrl-D) stops everything; every run writes a new `runs/<ts>/`
(`events.jsonl`, `logs/companion.log`, `summary.json`, `token`).

**Before the talk (once):** `uv sync --all-extras` (includes `sounddevice`; Linux also needs
`sudo apt install libportaudio2`), `./edith fetch voice` (Moonshine + Kokoro, ~540 MB, needed for
any audio path), then `./edith doctor --skip-android --demo`: it loads Moonshine and opens the
mic at 16 kHz, so a broken install shows up now, not on stage. Check the mic end to end with
`uv run python -m edith_companion.voice.mic_demo` (Enter talks, Enter stops, prints FINAL/PARSE).
Typed and `--script` demos run the companion with `EDITH_ASR=off` (no model load, no noise).

### A. Typed (no audio, always works)
```bash
./edith up --demo
```
Type spoken-style utterances: `drone one scout nai one` → the card
`DRONE 1 → LAUNCH + SEARCH NAI 1` → wait ~1 s (600 ms lockout) → `confirm` → `proposal drone1:
await_confirm -> confirmed -> dispatched`, `drone1 mode AUTO.MISSION`. Then
`drone two overwatch my position radius one five zero`, `confirm`, `/jam drone2 25`,
`/tap triple` or `/stop` (HOLD ALL), `abort abort`. `/jam` and `/tap` check their arguments
(`/jam drone2 2O` prints the usage; `/tap tripple` is not a HOLD ALL). `./edith up --demo --script
[--speed 4]` plays the whole vignette with narration instead (6 min, or 90 s at speed 4).

### B. Laptop microphone
```bash
./edith up --demo --mic
```
Prints `MIC: press Enter (or type /ptt) to start talking, Enter again to stop.` Press Enter,
say the command, press Enter: the panel prints e.g. `heard: 'Drone 1 orbit checkpoint 3.'
(moonshine-voice-0.1.6/small-streaming-en, press SNR 34 dB)` then the card; press Enter, say "confirm", press Enter. The audio goes over the same
WebSocket the glasses use (20 ms frames, 300 ms pre-roll, 150 ms tail) to the companion's
VoiceService (Moonshine, `written` profile). Typed lines still work alongside. Without
`sounddevice`/PortAudio, or when the device refuses 16 kHz, it prints `--mic: no microphone (…)`,
the install line, and `Falling back to typed input.`
- `heard: ''` plus `!! ASR FAILED on the companion: <error>`: Moonshine did not load (the panel
  quotes the companion log). Typed lines and `/touch` still work; fix with
  `./edith doctor --demo` after the talk.
- Say "confirm" alone, nothing else in the press; "confirmed"/"confirm, over" never confirm.
- **TOO LOUD · TAP TO CONFIRM** (toast, and `confirm refused (rule 6): too loud: press SNR …`):
  the room is too noisy for a voice confirm (L28, < 10 dB). Type `/touch` (companion touch
  hold) — the card is still open — or move somewhere quieter.
- NAI names: the demo scenarios list Moonshine's usual spellings of "NAI one/two" (`nigh one`,
  `nye one`, `ni one`, `and i one`, `n a i one`, …) as aliases, so "drone one scout NAI one" works.
  If you get `voice: SAY_AGAIN`, re-say it or use **"drone one orbit checkpoint three"**.

### C. WAV injection (rehearsal, no mic)
```bash
./edith up --demo --wav runs/voice/scout.wav [--wav more.wav]   # each WAV = one PTT press at start
```
Prints `>> WAV press sent: <path>` and then the same `heard:`/card lines. At the prompt,
`/wav <path>` injects another (e.g. a "confirm" WAV). 16-bit PCM WAV, any rate/channels. Make
WAVs with `mic_demo --save runs/voice/take.wav` or Kokoro (after `./edith fetch voice`):
```bash
uv run python -m edith_companion.voice.synth "drone one scout nai one" -o runs/voice/scout.wav --voice am_michael
uv run python -m edith_companion.voice.synth "confirm" -o runs/voice/confirm.wav --voice am_michael
```
(`--snr-db N` mixes pink + babble noise at N dB; below 10 dB a voice "confirm" is refused as
TOO LOUD, L28).

### D. Real glasses (the presentation)
```bash
./edith up --demo --glasses            # laptop and glasses on the same Wi-Fi
```
Prints a `REAL GLASSES` box: the laptop's LAN IP, the WS port (7400), this run's token, and the
exact line to provision the glasses over USB (docs/bringup/INSTALL.md §7):
`adb shell am start -n edith.glasses/edith.app.HudActivity --es ws ws://<ip>:7400/v1/ws --es token <token>`
(or `tools/bringup.sh --hud --token <token>`). The panel prints `GLASSES CONNECTED (glasses, …)`
when the HUD connects (`REFUSED … wrong token?` if the token is stale: re-run the adb line).
The operator holds the temple to talk (PTT audio → VoiceService → Moonshine) and **confirms on
the glasses** (voice "confirm" or the temple) after the card appears. Typed lines at `say>` may
propose and stop: they go to the companion over **loopback HTTP only** (`/ui/say`,
`Authorization: Bearer <token>`; never over the WebSocket, which keeps text injection off, C87)
as a press of the connected glasses session. A typed `confirm` is refused (`typed confirm is
refused with --glasses: confirm on the glasses, or /touch`, L29): `/touch` (companion
touch-confirm of the open card) is the presenter's confirm. `/tap triple` or `/stop` is HOLD ALL
(`/ui/stop`). Refused combinations: `--glasses` without `--demo`, with
`--script/--mic/--wav/--headless/--emulator`, `--assets px4`, or `--speed` ≠ 1. Pass `--token T`
to keep a token across restarts (the glasses remember the last one), `--glasses <ip>` if the
printed IP is wrong (VPN, several NICs).

### HOLD ALL from another terminal (every mode)
```bash
./edith stop                        # newest runs/<ts>/token, port base from its supervisor.json
./edith stop --run-dir runs/<ts>    # a given run;  or: --port-base N --token T
```
POSTs `/ui/stop` (loopback, Bearer token) to the running companion: a safety stop of every
drone (`source: companion`), the same as `/stop` at the prompt or a temple triple tap. Prints
`HOLD ALL sent to [...]` (and any asset it could not reach) and exits 0; exits 1 when no
companion answers or the stop was not issued.

### If something hangs
| symptom | fix |
|---|---|
| `port(s) already in use: tcp/7400 (ws) …` | an earlier `edith up` is still running (another terminal?): stop it, or add `--port-base 100` (then WS is 7500) |
| `refusing to reuse run dir` | drop `--run-dir` (a fresh `runs/<ts>/` each time) or pick a new one |
| no `say>` after ~20 s / `companion /healthz not up` | `tail runs/<ts>/logs/companion.log` |
| `!! COMPANION DOWN: companion exited (code N)` | the companion log tail follows it; the demo stops by itself: `./edith up --demo` again |
| `COMPANION NOT ANSWERING` (glasses mode) | the companion stopped answering `/ui/hud`; if it lasts, Ctrl-C and restart |
| `heard:` never appears after a press | first press loads Moonshine (~1 s); `no ASR on the companion` → `./edith fetch voice`; `ASR FAILED` → typed lines / `/touch`, then `./edith doctor --demo` |
| card shown, "confirm" does nothing | `confirm refused (rule 3…)` = said it inside the 600 ms lockout, say it again; `rule 6: too loud` → `/touch`; card gone = expired (10 s), re-issue the command; typed in `--glasses` → confirm on the glasses or `/touch` |
| glasses show `COMPANION LOST — LOCAL ONLY` / panel says `GLASSES DISCONNECTED` | same Wi-Fi, IP from the box, laptop firewall allows TCP 7400; re-run the adb line |
| prompt stuck while `[talking]` | press Enter once (ends the press); Ctrl-C always exits and stops the Mock drones |
| anything else | Ctrl-C, then `./edith up --demo` again: every run starts from a clean `runs/<ts>/` |
