# WS-H requests and replies

## 2026-11-29 · WS-H → WS-C · reply: banner row-2 templates and font path
- Row-2 templates are defined in `docs/spec/hud.md` §10.1 and in code at
  `edith_companion.alerts.row2` (`row2.SAMPLES` = worst cases; all ≤320 px at 20 px, so text +
  80 px queue ≤400 px). Please sweep `row2.SAMPLES` in D4.
- Font lookup in `hud/textfit.py` now matches `intent/textfit.py` (env, `glasses/**`,
  `models/fonts/`, `data/fonts/`). Bundling `B612-Bold.ttf` under `glasses/hud-core/` lands with
  D11 (the Kotlin HUD task), not D3c.

## 2026-11-29 · WS-H → WS-B · wiring D3c
- what: build a `hud.WorldView` per HUD tick and call
  `HudProjector.project_dict(view, alert_engine.view(now))`; feed `AlertEngine` with
  `offer(alert, now, track)`, `on_hud_event`, `set_card_open`, `respond`, `gesture_dismiss`
  (after the 400 ms double-tap hold), `slide_back`, and `tick(now)` at ≥2 Hz. Act on
  `Effects.feedback` (publish), `Effects.invalidate_card` (safety → INVALIDATED).
- blocking: D6.

## 2026-11-29 · WS-H → WS-A · optional schema addition (not blocking)
- what: `HudState.proposal.queue?{count, warning, caution, advisory}` (additive).
- why: while a card is open with no banner alert underneath, a queued CAUTION's `+N` has
  nowhere to go (the queue lives only on `alert`). Today the engine keeps the covered banner
  alert in `HudState.alert` with its queue, which covers the D3c case.
