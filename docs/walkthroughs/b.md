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

D6 status: scout → AUTO.MISSION, overwatch → POSCTL.ORBIT, orb2 → expired (0 MOTION),
jam → D2 `lost` at ~20 s and AUTO.RTL after the 5 s hold, "attack" → REJECTED, triple-tap →
ALL HOLD. Not yet: perception alerts (needs D7 simd FrameMeta/FrameTruth for gt_detector), TAK
router-flush and teammate expects (teammate sim not started), and the expect evaluator.

Module map: `gateway` (WS :7400 `/v1/ws`, HTTP :7401), `bus` (pub/sub), `eventlog`
(`runs/<ts>/events.jsonl`), `world` (model + `MinimalHudProjector`), `config`, `assets`
(`AssetAdapter`, `outbound.py` gate, `link.py` monitor), `tools/edith_tools/fake_glasses.py`
(`FakeGlasses`), `tools/edith_tools/supervisor/` (`edith up`).
