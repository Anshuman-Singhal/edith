# Walkthrough: alerts and the HUD (D3c, D11)

Policy lives on the companion and layout on the glasses: the companion decides *what* is shown
(one banner alert, the card, the inset, the entities) as one `HudState`; the glasses decide where
the pixels go. Spec: [hud.md](../spec/hud.md) (§10 companion side, §11 glasses side).

```bash
uv run pytest companion/tests/alerts companion/tests/hud -q        # engine rules + projector goldens (schema-validated)
./edith hud replay-goldens                                         # companion goldens -> emulator --replay -> runs/hud/replay/
./edith glasses golden                                             # Kotlin renderer goldens + lints (Gradle, ~3 min cold)
./edith hud emulator --connect ws://127.0.0.1:7400/v1/ws --token T # live window against a running ./edith up
```

## Companion side (`companion/edith_companion/`)

- `alerts/engine.py` `AlertEngine`: one banner, ranked (`alerts/ranker.py`: tier wins, then
  score), flood collapse, the 60 s budget, card-open queueing, bare responses ("watch", "mark",
  "dismiss") and gesture dismiss with a 3 s undo. It is pure and clock-free; every call takes
  `now_ms` and returns `Effects` the wiring acts on. It is the one owner of DISMISS suppression
  (L31).
- `alerts/row2.py`: the only strings producers put in an alert's second row; `row2.SAMPLES` are
  the worst cases the width tests sweep.
- `hud/projector.py` `HudProjector`: `WorldView` (`hud/world_view.py`) + the engine's view →
  `HudState` v2, fitted with `hud/textfit.py` (measured B612-Bold widths, the one text-fit
  module). Tentative tracks are not drawn.
- The gateway sends `hud.state` at ≤10 Hz plus a 2 Hz heartbeat; the glasses answer with
  `hud.event` (`card_shown` from the draw pass, `alert_shown`, …), which the safety core needs
  before a confirm counts (C105).

## Glasses side (`glasses/`)

`:hud-core` draws one 640×480 eye (`HudRenderer`) and records it once into both stereo slots
(`HudStereoView`); `HudEventEmitter` reports what each frame contained. The WebSocket client is
`CompanionLink` in `:hud-session`, shared by the APK and the desktop emulator, and `:input-fsm`
classifies raw touches. Module map: [glasses.md](glasses.md#code-map-glasses).

Goldens: companion `companion/tests/hud/golden/*.json` (`EDITH_REGEN_GOLDENS=1`), Kotlin
`glasses/hud-core/src/test/resources/goldens/` (`EDITH_REGEN_GOLDENS=1 ./edith glasses golden`).
Both are provisional until Alisha reviews them.
