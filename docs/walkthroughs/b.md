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

D6 status (2026-12-01): the vignette runs end to end in ~100 s wall, peak CPU ~98 % of 2
cores, **15/19 expects pass**. The 4 failures are all the deer-1 chain: gt_detector never detects
the deer (≈5.7 px tall at detector input vs `min_px_h` 8), so no alert, no `dism` event (see
docs/requests/b.md). `./edith test e2e` runs it (fails until that is fixed).

## Live demo (presentation)

```bash
./edith up --demo                      # type: "drone one scout nai one", "confirm",
                                       # "drone two overwatch my position radius one five zero",
                                       # "/jam drone2 25", "/tap triple", "abort abort", "/quit"
./edith up --demo --script             # plays the vignette at speed 1 with narration (6 min)
./edith up --demo --script --speed 4   # same, 90 s
```
The panel prints the read-back card, proposal transitions, voice outcomes, alerts, toasts,
safety stops, link/mode changes and a status line per drone. Utterances are spoken style
(what the ASR would output): numbers as words ("radius one five zero").
