# WS-B walkthrough: companion runtime (D3a)

```bash
# 1. adapter contract suite vs MockVehicle at 10x (arm→takeoff→goto→orbit→search→hold→rtl→land,
#    landed+search, landed+orbit, DLL case) — ~25 s wall
./edith test contract -k contract_mock
# 2. gateway, FakeGlasses, classifier, link monitor, fence read-back, supervisor rules
uv run pytest companion/tests/gateway companion/tests/assets companion/tests/test_runtime_core.py tools/tests/b -q
# 3. supervisor: refusals and a skeleton run (Mock + linkshaper + companion, /healthz, runs/<ts>/)
./edith up --emulator sbs --speed 4                     # exit 2: refused (C94)
./edith up --headless --speed 4 --dry-run               # prints the process plan
./edith up --headless --speed 4 --n-assets 2 --duration 20
curl -s localhost:7401/healthz                          # while it runs
# 4. the headless vignette (D6 in progress): FakeGlasses says/confirms over the real WS,
#    SafetyCore dispatches, Mock flies, linkshaper jams D2, triple-tap holds both (~95 s wall)
./edith up --headless --scenario scenarios/demo_vignette.yaml --assets mock --detector gt --speed 4
jq -c 'select(.kind|test("safety.proposal.transition|safety.safety_stop|asset.mode|asset.link"))' runs/<ts>/events.jsonl
```

D6 status (2026-12-01): the vignette runs end to end in ~100 s wall, peak CPU ~85 % of 2
cores, **19/19 expects pass** (vignette `gt_detector.min_px_h: 5` so the deer is detectable).
`./edith test e2e` runs it.

## Presenter guide

Every mode runs Mock drones at speed 1 with the vignette scenario and prints one live panel:
read-back cards (boxed), `proposal … -> …` transitions, `heard: '<text>' (<engine>, press SNR
<n> dB)` for every press, `voice: PROPOSED|SAY_AGAIN|NOOP|…`, toasts, alerts, safety stops, link
and mode changes, and a `[status]` line per drone. Startup takes ~10 s and ends at a `say>`
prompt. `/quit` (or Ctrl-C, or Ctrl-D) stops everything; every run writes `runs/<ts>/`
(`events.jsonl`, `logs/companion.log`, `summary.json`).

**Before the talk (once):** `uv sync --all-extras`, `./edith fetch voice` (Moonshine + Kokoro,
~540 MB, needed for any audio path), and for the laptop mic `uv pip install sounddevice` (Linux:
also `sudo apt install libportaudio2`). Check the mic with
`uv run python -m edith_companion.voice.mic_demo` (Enter talks, Enter stops, prints FINAL/PARSE).

### A. Typed (no audio, always works)
```bash
./edith up --demo
```
Type spoken-style utterances: `drone one scout nai one` → the card
`DRONE 1 → LAUNCH + SEARCH NAI 1` → wait ~1 s (600 ms lockout) → `confirm` → `proposal drone1:
await_confirm -> confirmed -> dispatched`, `drone1 mode AUTO.MISSION`. Then
`drone two overwatch my position radius one five zero`, `confirm`, `/jam drone2 25`,
`/tap triple` (HOLD ALL), `abort abort`. `./edith up --demo --script [--speed 4]` plays the whole
vignette with narration instead (6 min, or 90 s at speed 4).

### B. Laptop microphone
```bash
./edith up --demo --mic
```
Prints `MIC: press Enter (or type /ptt) to start talking, Enter again to stop.` Press Enter,
say the command, press Enter: the panel prints e.g. `heard: 'Drone 1 orbit checkpoint 3.'
(moonshine-voice-0.1.6/small-streaming-en, press SNR 34 dB)` then the card; press Enter, say "confirm", press Enter. The audio goes over the same
WebSocket the glasses use (20 ms frames, 300 ms pre-roll, 150 ms tail) to the companion's
VoiceService (Moonshine, `written` profile). Typed lines still work alongside. Without
`sounddevice`/PortAudio it prints `--mic: no microphone (…)`, the install line, and
`Falling back to typed input.`
- Say "confirm" alone, nothing else in the press; "confirmed"/"confirm, over" never confirm.
- **TOO LOUD · TAP TO CONFIRM** (toast, and `confirm refused (rule 6): too loud: press SNR …`):
  the room is too noisy for a voice confirm (L28, < 10 dB). Type `/touch` (companion touch
  hold) — the card is still open — or move somewhere quieter.
- NAI names: Moonshine writes "NAI one" as `NI-1`/`nigh one`/`9-1`, which the vignette gazetteer
  does not list yet (WS-D request in docs/requests/c.md). Until then use **"drone one orbit
  checkpoint three"**, **"… CP 3"** and **"drone two overwatch my position radius one five zero"**
  (all three Kokoro voices round-trip), or spell "N-A-I one"; `voice: SAY_AGAIN` = re-say it.

### C. WAV injection (rehearsal, no mic)
```bash
./edith up --demo --wav runs/voice/scout.wav [--wav more.wav]   # each WAV = one PTT press at start
```
Prints `>> WAV press sent: <path>` and then the same `heard:`/card lines. At the prompt,
`/wav <path>` injects another (e.g. a "confirm" WAV). 16-bit PCM WAV, any rate/channels. Make
WAVs with `mic_demo --save runs/voice/take.wav` or Kokoro (`edith_companion.voice.synth`).

### D. Real glasses (the presentation)
```bash
./edith up --demo --glasses            # laptop and glasses on the same Wi-Fi
```
Prints a `REAL GLASSES` box: the laptop's LAN IP, the WS port (7400), a fresh token, and the
exact line to provision the glasses over USB (docs/bringup/INSTALL.md §7):
`adb shell am start -n edith.glasses/edith.app.HudActivity --es ws ws://<ip>:7400/v1/ws --es token <token>`
(or `tools/bringup.sh --hud --token <token>`). The HUD connects; the operator holds the temple
to talk (PTT audio → VoiceService → Moonshine) and says "confirm" after the card appears. Typed
lines at `say>` also drive the HUD: they go to the companion over **loopback HTTP only**
(`/ui/say`, token-checked; never over the WebSocket, which keeps text injection off, C87) as a
press of the connected glasses session. `/touch` touch-confirms the open card; `/tap triple` is
HOLD ALL. Refused combinations: `--glasses` with `--script/--mic/--wav/--headless/--emulator`,
`--assets px4`, or `--speed` ≠ 1. Pass `--token T` to keep a token across restarts (the glasses
remember the last one), `--glasses <ip>` if the printed IP is wrong (VPN, several NICs).

### If something hangs
| symptom | fix |
|---|---|
| no `say>` after ~20 s / `companion /healthz not up` | `tail runs/<ts>/logs/companion.log`; port busy → add `--port-base 100` (then WS is 7500) |
| `heard:` never appears after a press | first press loads Moonshine (~1 s); `no ASR on the companion` → `./edith fetch voice`; still nothing → `/quit` and restart |
| card shown, "confirm" does nothing | `confirm refused (rule 3…)` = said it inside the 600 ms lockout, say it again; `rule 6: too loud` → `/touch`; card gone = expired (10 s), re-issue the command |
| glasses show `COMPANION LOST — LOCAL ONLY` | same Wi-Fi, IP from the box, laptop firewall allows TCP 7400; re-run the adb line |
| prompt stuck while `[talking]` | press Enter once (ends the press); Ctrl-C always exits and stops the Mock drones |
| anything else | Ctrl-C, then `./edith up --demo` again: every run starts from a clean `runs/<ts>/` |
