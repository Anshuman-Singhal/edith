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
