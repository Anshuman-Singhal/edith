# HUD spec (PLAN v3)

Normative detail for [PLAN.md §3.7](../PLAN.md#37-hud). Widths were measured by hud r2/r3 with PIL and fontTools on the bundled B612-Bold.ttf. B612 covers `→ · — … ± ° ◉` [probed r3]; `✕` is not in the cmap and is drawn as a vector.

## 1. Display facts

- **Per eye:** 640×480, about 24.2°×18.3°, 26.4 px/deg.
- **Vendor rules** ([RayNeo design spec](https://rayneo.gitbook.io/rayneo-devdoc/x-xi-lie/she-ji-gui-fan)):
  - Safe area x30–610 / y20–460.
  - Text ≥16 px; lines ≥2 px.
  - Black is transparent: no filled panels behind text.
  - APL ≤13% persistent and ≤25% transient.
  - ≤30 fps.
  - Red for warnings only.
- **Line heights (B612):** 35 px at 28 px, 25 px at 20 px, 20 px at 16 px. Line boxes exceed the row pitch, so every geometry lint measures the **ink bbox** (Skia text bounds / Pillow `getbbox`), never the line box (C103).

## 2. Regions v2 (C65)

| Region | Box (x0,y0–x1,y1) | Content |
|---|---|---|
| Mini-map | 30,20–190,180 | Heading-up, r=76 px. Default 500 m, rings at 50/100%. Voice "map" sets 250/500/1k/2k. ≤12 symbols, then clusters |
| Status strip | 30,184–190,204 | `TAK` `GPS` with vector status dots, then companion battery %. **DATA line** `DATA 45s` at 30,206–165,226, only when stale |
| Heading tape | 200,20–420,58 | ±55° compressed (2 px/°), 10° ticks, cardinals, boxed 3-digit heading. Carets at y46–58. Vector clamps at the ends |
| Drone inset | 440,20–610,148 | 170×128 of the 320×240 video. Contrast-stretched without lifting blacks |
| Inset label | 440,150–610,166 | `D2 · LIVE · 0.4s` / `D2 · FROZEN 3s` (122 px) plus a vector slash when the frame is >1 s old |
| Drone chips | 440,170–610,204 | `D1 ORBIT 62%` `D2 LINK✕ RTL 0:12` (16 px; ✕ is vector). **≤2 chips at a 17 px pitch**; more drones collapse into `+N D` (C103) |
| Center clear zone | **190,150–430,326** (±4.5°, C103) | Nothing persistent. Only the conformal caret band y232–248, \|Δ\|≤11°, hidden at yaw rate >60°/s or heading unc >10°. No reticle |
| Banner / card | 60,330–580,424, **fixed** | Rows of 28/20/20 px at pitch 32/24/24 |
| Voice row | 30,432–250,458 | Vector state shape + `LISTENING` / `READY` / `PROCESSING` / `MUTED` / `VOICE OFFLINE`. `REC` at x215–250 |
| Transcript | 260,432–610,458 | 16 px last heard, ellipsized at the **head**, fades after 3 s |
| Confirm hint | 30,432–610,458 (replaces the voice row and transcript while `voice.state=await_confirm`) | `◉ say CONFIRM / CANCEL · hold 2 fingers` (307 px). Built from `proposal.confirm_with`, so it never advertises a disabled method |

## 3. Text-fit rules (C65)

- Fit is checked by **measured width on the bundled TTF**, never by character count.
  - Card rows and banner row 3: ≤490 px at 20 px.
  - **Banner row 1 (C102): ≤470 px at 28 px**, with only the 32 px tier glyph reserved. Row 1 is composed on the glasses with the live clock, so fixtures alone cannot prove fit.
  - **Banner row 2: ≤400 px at 20 px.** The `+N` queue indicator (≤100 px with its tier glyphs: `+99` measures 99 px) sits at the right end of row 2, so row-2 text is fitted to ≤300 px.
  - **Alert `label` is an enum**, each value ≤160 px at 28 px [measured r3, Pillow on B612-Bold]: `PERSON` 111, `VEHICLE` 113, `GEOFENCE` 143, `TEAMMATE` 154, `D<n> LINK` 109, `TAK LINK` 123, `D<n> BATT` 116, `D<n> TASK` 113, and the flood label `<n> NEW` (111 at n=12). Kinds with no bearing (link, battery, task, TAK) render the label only.
  - The worst bearing tail is ` · 12 o'clock · ~950 m` (302 px; `~` is dropped at ≥1 km), so the worst row 1 is `TEAMMATE` + tail = 456 px.
  - **Tests:** D4 (Pillow) and D11 (Skia) both render every label × 12 clocks × {~50…~950 m in 50 m steps, 1.0…1.5 km in 0.1 km steps} and assert ≤470 px.
- **Read-back rows.** The read-back is `readback.rows[2]`:
  - Row A: `<CALLSIGN> → <STEPS> <TARGET>`
  - Row B: `<MGRS-8> · <size/R> · ALT n m`
  - ETA moves to the `SENT` state.
- **Text codepoints.** Every text codepoint must be in the bundled font's cmap (lint). If `→` or `·` is missing from the cmap, `Glyphs.kt` draws it.

## 4. Palette (C29, L6)

| Token | sRGB | Use |
|---|---|---|
| `fg` | `#E8FFE8` | Text, tape, rings (40%) |
| `friend` | `#33DDFF` | Teammates, own drones |
| `unknown` | `#FFD400` | All machine detections; CAUTION tier |
| `warning` | `#FF3030` | WARNING border and glyph; human-reclassified hostile only |
| `ok` | `#44FF66` | Voice and link nominal |
| `night` | `#33FF66` at the minimum readable level (target <5 cd/m², measured) | Night mode: everything dim green, APL ≤3%, rings off. The inset is on request only, mapped to green luminance, ≤8% transient APL, and auto-closes after 10 s (C65) |

## 5. Symbology and vector glyphs (C65)

`hud-core/Glyphs.kt` draws every symbol as a 2–3 px vector path. No symbol depends on a font:

- Tier glyphs: ▲ WARNING, ◆ CAUTION, ⓘ ADVISORY.
- Voice shapes: filled dot, ring, three dots, square, ✕.
- Link ✕, tape clamps ◄ ►, the countdown bar and the confirm-hint ◉.
- The progress ring for two-finger hold.
- Status dots.
- The 2525-like symbols below, at 12 px.

| Entity | Symbol |
|---|---|
| Self | `fg` chevron |
| Teammate (incl. friend-associated tracks, C52) | Cyan filled circle with heading tick |
| Own drone | Cyan "∩" plus its number |
| Machine detection | Yellow open quatrefoil with P/V letter (C05) |
| Human-marked contact (`entities[].marked`) | Filled quatrefoil |
| Human-reclassified hostile | Red open diamond |
| Stale | Dashed after 30 s; "last known 2m" after 120 s; removed at 5 min |

## 6. Alert banner and confirm card

```
◆ VEHICLE · 2 o'clock · ~400 m                            row1 28 px ≤470 px, live clock
  DRONE 2 · UNKNOWN · 12 s                     +2 ◆▲      row2 20 px ≤400 px + queue
  say WATCH · MARK · DISMISS                              row3 20 px
```
The 2 px tier border flashes at 2 Hz for 2 s, then holds steady (≤3 Hz).

```
CONFIRM TASK                              [=========  ] 10s    header + vector bar (28 px)
DRONE 1 → LAUNCH + SEARCH NAI 1                                 row A (20 px, ≤490 px)
16T CK 6100 3704 · 300 m sq · ALT 60 m                          row B (20 px, ≤490 px)
◉ say CONFIRM / CANCEL · hold 2 fingers                         (voice row, 16 px)
```

**States:**
- Lockout: the hint reads `…`.
- Timeout: `NOT SENT — timed out`. The card never auto-confirms.
- After confirm: `SENT · ETA 2 min` → `ACK DRONE 1`, or yellow `NO ACK — link` after 3 s.
- Stop toasts: `ALL HOLD`, `D2 HOLD`, and `D2 HOLD NOT SENT · LINK` when the link is lost (C50).
- Gesture dismiss: `DISMISSED · slide back to undo` for 3 s before it commits (C47).

**Card rules (C81):**
- While a card is open, CAUTION and ADVISORY alerts queue (`+N`, drawn in the card's header row from
  `proposal.queue`: every alert behind the card, the covered banner alert included). The card covers the banner, so the glasses send `alert_cleared` when the card covers it and `alert_shown` again when the card closes; bare alert responses are NOOP meanwhile ([voice §5](voice.md#5-confirmation-c48-single-owner-companionedith_companionsafetyconfirm_rulepy), C101).
- A WARNING invalidates the card.
- No declutter level hides the card, stop toasts, voice state or a WARNING.

## 7. Input (C46, C47)

The glasses `InputFsm` runs on raw pointer events in `HudActivity.dispatchTouchEvent`, before super. hud-core contains no pointer modifiers (lint).

- **Hold vs slide (C106):** PTT requires movement below the system touch slop for the first 300 ms; otherwise the gesture is a slide, so a slow slide never opens PTT and `slide_back` undo still works. Slide fwd/back direction follows the system "natural mode" setting; it is mapped in `platform-rayneo` and recorded in T6.
- **Multi-tap window (C106):** taps belong to one `gesture_seq` only if each follows the previous UP within ≤300 ms, so a slow triple-tap is never split into a double-tap plus a tap.
- **`hud.event` emission (C105):** `card_shown{ref=proposal_id}` is emitted exactly once per proposal, from the draw pass of the first frame that contains the card (never on message receipt), re-emitted after a reconnect while the card is visible, and followed by `card_cleared` on removal. `alert_shown` / `alert_cleared` follow the same rule.

| Gesture | Glasses emit | Companion action |
|---|---|---|
| Single-pointer hold ≥300 ms (right pad `cyttsp5_mt`) | `ptt_down{held_ms}` + pre-roll audio from DOWN; `ptt_up` | PTT. A second pointer before 300 ms cancels it, and the buffer is discarded |
| Slide down | `slide_down` | Show queue |
| Slide fwd / back | `slide_fwd` / `slide_back` | Next / prev alert. `slide_back` during the undo window undoes a dismiss |
| Double tap | `double_tap{gesture_seq}` | **Held 400 ms**, dropped if `triple_tap` with the same `gesture_seq` follows. Then: CANCEL if a card is open, else DISMISS if `alert.gesture_dismiss` (false on WARNING) |
| Triple tap | `triple_tap{gesture_seq}` | **SAFETY STOP: hold all** (L1, C08), no delay |
| Two-finger hold, raw-timed, with progress ring | `two_finger_hold{duration_ms, ctx}` (ctx captured at the first DOWN) | CONFIRM if ≥1000 ms, `touch_temple` is enabled, and the voice §5 lockout, card-context and expiry rules pass (C101). Never opens a voice session |
| Single tap | `tap` | None by default. In the toggle-PTT fallback: a confirmed single tap (450 ms with no second tap) toggles PTT (8 s cap); the pre-roll ring is kept through the 450 ms decision (C109) |
| BT HID PTT key | `bt_ptt_down{held_ms, ctx}` / `bt_ptt_up` | PTT (study, both arms; C72); a press under voice §5 |

- Input is ignored within 300 ms of a wear-state change.
- The SDK click sound is off while PTT is armed.
- T7 logs the raw event sequence of a triple-tap and DOWN → first captured audio frame (pass ≤100 ms).

## 8. Stereo rendering (L5, C65)

- **Compositor:**
  - `StereoCompositor` derives each slot from the measured window: `w/2 × h` in SBS, `w × h` in MONO.
  - It scales the 640×480 canvas to fit. Nothing hard-codes 640.
- **Rendering:**
  - The HUD is recorded once into a Compose `GraphicsLayer` and drawn into both slots with one global `dx`.
  - `dx` defaults to 0, with no per-element disparity.
- **T5 checks:**
  - Circle-aspect check: a squashed circle means the stereo mode is wrong.
  - L-only and R-only glyphs.
- **T16 swatches:** `fg`, `friend`, `#FFD400`, `#FF3030`.

## 9. Lints and goldens (D11)

- **APL:** mean linear luminance (0.2126R + 0.7152G + 0.0722B after sRGB decode) over one eye.
  - Persistent states are measured with the inset and banner closed: ≤13% (night ≤3%).
  - Transient states: ≤25%.
- **Geometry:** every text run's **ink bbox** lies inside its region. Nothing is drawn in the clear zone (190,150–430,326) except the caret band.
- **Minimums:** text ≥16 px; stroke ≥2 px.
- **Font coverage:** every codepoint is in the cmap.
- **Golden list (≥24 states × 2 views):**
  - Each alert tier, plus flood collapse.
  - The C09 card, lockout `…`, timeout, `NO ACK`, `SENT`, `SENT · ETA`, and the card's `+N` with no banner under it.
  - Stop toasts and `HOLD NOT SENT`.
  - Night, plus night with inset.
  - `FROZEN`, `COMPANION LOST — LOCAL ONLY`, `HDG ±`, `DISMISSED · undo`.
  - DATA stale line, declutter MIN/WARN, the quiet-mode hint.
- **Approval (C106):**
  - In Phase B the builder commits **provisional** goldens plus a contact sheet; D11 diffs against those.
  - Alisha's approval of the contact sheet is a post-handoff gate (by Dec 17), after which the approved set replaces the provisional one.
  - Goldens are approved on Linux only. Other OSes run the lints only (C77).

## 10. Companion side: `alerts` + `hud` projector (D3c)

Code: `companion/edith_companion/alerts/` (`AlertEngine`, `ranker`, `row2`) and
`companion/edith_companion/hud/` (`HudProjector`, `HudSettings`, `WorldView`, `textfit`).
Tests and goldens: `companion/tests/{alerts,hud}/` (`EDITH_REGEN_GOLDENS=1` regenerates
`companion/tests/hud/golden/*.json`; every emitted `HudState` is validated against `schemas/v1`).

### 10.1 Banner row-2 templates (the only strings in `Alert.row2`)

Producers build row 2 with `edith_companion.alerts.row2`. Each template's worst case is
≤300 px at 20 px (measured, B612-Bold), so text + the `+N ◆▲` queue (≤100 px) is ≤400 px (C102).
`row2.SAMPLES` holds the worst cases for the D4 / D11 sweeps. Widths come from the one
`hud/textfit.py` (max(advance, ink right edge)), which the D4 intent checks import too.

| Kind | Template | Example |
|---|---|---|
| new_contact, contact_close | `<SOURCE CALLSIGN> · <AFFIL> · <age>` (AFFIL is `UNKNOWN` for every machine source, I6; age `12 s`, then `3 min`) | `DRONE 2 · UNKNOWN · 12 s` |
| link_lost | `LINK LOST · RTL m:ss` / `LINK LOST · LAND m:ss` / `LINK LOST · HOLDING` / `LINK DEGRADED` | `LINK LOST · RTL 0:12` |
| battery_low | `BATT <pct>% · <MODE>` | `BATT 24% · ORBIT` |
| task_status | `<VERB> · <STATUS>` | `SEARCH · COMPLETE` |
| tak_link | `TAK LOST · QUEUED <n>` / `TAK RESTORED` | `TAK LOST · QUEUED 12` |
| geofence | `<CALLSIGN> · OUTSIDE FENCE` | `DRONE 1 · OUTSIDE FENCE` |
| teammate_stale | `<CALLSIGN> · NO PLI <age>` | `VIKING 1-2 · NO PLI 2 min` |
| flood (`<n> NEW`) | `MULTIPLE CONTACTS` / `MULTIPLE ALERTS` | |

For track alerts the projector recomputes row 2 (live age) and bearing/range/ce from the
track; kinds with no bearing and floods send `bearing_deg|range_m|ce_m = null`. Row 3 is
`say ` + the alert's actions (`say WATCH · MARK · DISMISS`), ≤490 px. Every row is fitted by
measured width and tail-ellipsized (`…`) if a producer overruns.

### 10.2 Engine rules beyond §6

- Flood collapse applies to CAUTION and ADVISORY only; each WARNING is shown on its own. A flood
  offers `DETAILS · DISMISS`: `details` expands it back into the queue, `dismiss` dismisses (and
  suppresses) every member; `watch`/`mark` on a flood → NOOP + `SAY DETAILS`.
- The 60 s budget (≤2 shown) delays CAUTION/ADVISORY in the queue; WARNING and re-shown
  (pre-empted) alerts bypass it. Never-shown alerts do not expire (C100): an alert's TTL runs
  from its first display, so an alert that waited in the queue still gets its full time on
  the banner. Producers retract with `AlertEngine.clear(ref)`.
- Producers re-offer a live ref on every update; the engine updates it in place (same
  `alert_id`, created and expiry kept) and logs no new `alert.created`. An in-place escalation
  to WARNING (a contact closing inside 150 m becomes `contact_close`) flashes it, takes it out
  of a flood or a pending gesture undo, and invalidates an open card.
- DISMISS suppression has one owner, the engine (L31): the 15 m same-class disc is centred
  where the track was when the operator dismissed it, is sticky for the dismissed track id,
  and gates CoT for tracks not yet published (`suppressed()`); already published tracks keep
  their CoT updates and their deletes.
- WATCH retires the banner and pins the alert (inset pinned); later bare responses with no
  banner displayed apply to the pinned alert (C109). MARK retires it; DISMISS retires,
  suppresses and unpins.
- During the 3 s gesture-dismiss undo window no new CAUTION/ADVISORY takes the banner.
- Toast priority: companion stop toasts (`ToastView.stop`) over engine toasts (`NO ALERT`,
  `DISMISSED · slide back to undo`).
- `slide_fwd`/`slide_back` alert browsing (outside the undo window) is P1.

### 10.3 Projection rules

- Mini-map: north-up ENU metres relative to the operator; entities beyond `map_range_m` are
  omitted (they keep their tape caret); priority self > alert subject > own drones > hostile >
  friends > marked > unknown > points; >12 symbols → 11 + clusters (cells of range/4).
  Friend-associated, dismissed and tentative (`new`) tracks are not drawn (C52). Track labels
  are `P`/`V`; the operator's WATCH/MARK/DISMISS sets the track's status (`watched`, `marked`,
  `dismissed`), which perception updates keep.
- Inset: WATCH-pinned alert feed > displayed alert feed (with `video.crop/<alert_id>`) >
  `show D<n>` request > tasked drone feed; never without a feed. Night: request only, closed
  10 s after the request. Label `D1 · LIVE · 0.4s` / `D1 · FROZEN 3s` (>1 s old).
  With video on, perception fills `WorldView.feeds` from each decoded drone feed (boxes:
  confirmed tracks reprojected into the newest frame, C56) and streams the inset's feed as
  `video.down/<asset>` JPEG 320×240 at ≤10 fps, plus one `video.crop/<alert_id>`.
- Card: `proposal.queue` counts the alerts behind an open card (the engine's queue plus the
  covered banner alert), in the tiers the declutter level shows; omitted when there are none.
  `HudBridge` applies the same `HudProjector.card` to the safety FSM's card block. Once `sent`,
  `proposal.eta_s` is the straight-line distance from the asset to `resolved_target` at the
  profile cruise speed (`HudSettings.cruise_mps`, `MPC_XY_CRUISE` = 10 m/s): an estimate, no climb.
- Declutter: `min` drops unmarked unknowns, points, clusters and ADVISORY banners; `warn`
  keeps self, own drones and the WARNING subject, and only WARNING banners. The card, toasts,
  voice state and WARNINGs survive every level.

## 11. Glasses side: `hud-core` + `emulator-desktop` (D11)

Code: `glasses/hud-core/` (KMP `commonMain` + `jvm`; D12 adds the android target),
`glasses/input-fsm/` + `glasses/hud-session/` (pure JVM, shared by the APK and the emulator) and
`glasses/emulator-desktop/`. `HudRenderer.draw(DrawScope, HudState?, Live)` draws one 640×480 eye and
returns the frame's text runs (for the lints) and what it contained (card / alert / inset, plus the
proposal held in the state) for `HudEventEmitter.onFrameDrawn` (C105). `HudStereoView` records the eye
once into a `GraphicsLayer` and draws it into the `StereoCompositor` slots of the measured window
(§8); it is the one stereo draw path of the APK and the emulator. `HudSession` + `CompanionLink`
(OkHttp) are the WS client (`sys.hello` role `glasses` or `emulator`, `hud.state` in, `hud.event` /
`input.event` / `voice.session.*` / `head.pose` out, `sys.ping` answered, reconnect → re-emit), and
`InputFsm` (`input-fsm`, also used by the selftest's T6/T7 replay) classifies raw touches.

### 11.1 Glasses-side rendering rules (provisional, for Alisha's review with the goldens)

- **Countdowns** run from receipt: remaining = `*_in_ms − (glasses-monotonic ms since the state arrived)`;
  the card bar is remaining / 10 s. Border flash uses `flash_until_ms − ts_ms` the same way.
- **Banner area priority:** COMPANION LOST > WARNING toast > card awaiting confirmation (`await_confirm` /
  `lockout`) > other toast (`until_in_ms` not expired) > card in a settled state (`sent`, `acked`, …) >
  undo > alert. A CAUTION or ADVISORY toast never displaces a card that can still be confirmed
  (`TOO LOUD · TAP TO CONFIRM`, `NO ALERT`, `REJECTED …` arrive while it is open; L28, C101). It goes
  to the **toast slot**: the text of the bottom row (instead of the confirm hint while
  `voice.state=await_confirm`, else instead of the transcript), 16 px in its tier colour. A settled
  card under a stop toast is not drawn and not yet `card_shown`.
- **WARNING toast over an open card** (`D2 HOLD FAILED · …`, `D2 TASK FAILED`; R2-8): nothing hides a
  WARNING (§5), so it takes the banner like any toast (tier border and glyph, 28 px, or 20 px if it does
  not fit). The card stays held (no `card_cleared`) but is not drawn, and the bottom row shows the voice
  row instead of its confirm hint, so a two-finger hold started meanwhile carries no `proposal_id`.
  When the toast ends the card is drawn again, not re-announced. Retiring the card (§6: a WARNING
  invalidates it) is the companion's job.
- **`card_cleared`** is sent only when the proposal leaves `HudState` (or is replaced), never because
  something local covers the card (COMPANION LOST, a toast). A card covered and drawn again is not
  re-announced. `alert_cleared` still follows what is drawn (the card covers the banner, §6).
- **Card headers by state:** `CONFIRM TASK` (+ `+N ◆` queue + bar + `Ns`), `SENT · ETA 2 min` (`SENT · <CALLSIGN>` without `eta_s`), `ACK <CALLSIGN>` (ok green),
  `NO ACK — link` / `NOT SENT — timed out` (yellow), `CANCELLED`. The callsign is row A before ` →`.
  The ETA counts down from receipt (`eta_s` − seconds since the state arrived): `ETA 45 s` under a minute,
  else whole minutes.
- **Confirm hint** (voice row, while `voice.state=await_confirm` and the card awaits): `◉` + the parts
  enabled in `confirm_with` (`say CONFIRM / CANCEL`, `hold 2 fingers`, `hold on phone`); `…` during
  lockout. The two-finger progress ring sits at the right end of that row.
- **COMPANION LOST — LOCAL ONLY:** socket down, not provisioned, or connected without a valid `hud.state`
  for 3 s (the companion heartbeats at 2 Hz) → yellow banner line, then the reason when known
  (`NOT PROVISIONED`, `AUTH REFUSED · 4401 bad token`, `AUTH REFUSED · 4403 …`, `LINK <code> <why>`,
  `BAD HUD.STATE · <error>`), then `last update Ns ago`. The last state stays drawn, the voice row
  reads `VOICE OFFLINE`, and the card is not drawn. After 4401/4403 the glasses stop reconnecting
  until re-provisioned; otherwise they retry at 0.25, 0.5, 1, 2 s, then every 2 s (±25% jitter).
- **MIC ERR:** the microphone did not open → the voice row reads `MIC ERR` (yellow) and PTT sends no
  `voice.session.start`. Each press opens the mic afresh and reads only its own result: an open that
  fails after `voice.session.start` (BT PTT opens the mic in the same step) sends
  `voice.session.stop` with reason `mic_error` (R2-3).
- **Debug overlay** (`debug=true`, bring-up only, never in a golden): up to 4 lines at 30,232–610,326
  (input source, slop, hold, mic source, RTT, rejected states, the last FSM outputs). Logcat tags:
  `edith.hud`, `edith.input` (every input and voice session), `edith.link`, `edith.mic`.
- **HDG ±:** `heading_unc_deg > 10` → yellow `±N°` beside the tape box, and the caret band is hidden.
- **DATA line** appears at `data_age_ms ≥ 10 s` (`DATA 45s`, then `DATA 2m`).
- **Quiet hint:** `quiet` with no transcript → `QUIET · banners held` in the transcript slot.
- **Chips:** `D1 ORBIT 62%` (cyan; yellow when the link is not ok or battery <25%); link lost →
  `D2 LINK` + vector ✕ + `<mode> m:ss` (`dll_countdown_s`). >2 assets → first chip + `+N D`.
- **Night:** every token maps to `#33FF66` × 0.45; rings off; the inset image is green-mapped at 50%.
- **Map:** heading-up, `range_m` label at the bottom right, own drones `∩` + number, P/V drawn as vector
  letters inside the quatrefoil (no text below 16 px).

### 11.2 Lints and goldens (all in `./edith glasses test`; `./edith glasses golden` = `gradle golden`)

`LintTest` checks, on every golden state: text-run **ink bbox** (Skia `Font.measureText`) inside its
region and the safe area; text ≥16 px; every codepoint in the B612 cmap; no lit pixel in the clear zone
outside the caret band; APL (persistent = state minus alert/card/toast/undo/inset: ≤13%, night ≤3%;
full state ≤25%, night ≤8%); palette only (each ink pixel is a scaled palette token, ≤1% blend
pixels; video excluded in day); stroke widths ≥2 px in source; no pointer modifiers; the C102 sweep
(every label × 12 clocks × {50…950 m, 1.0…1.5 km} ≤470 px at 28 px, labels ≤160 px). `GoldenTest`
renders 36 states × {eye, SBS} and diffs against `glasses/hud-core/src/test/resources/goldens/`
(≤0.5% of pixels off by >16/255); `EDITH_REGEN_GOLDENS=1 ./edith glasses golden` rewrites them and
`contact-sheet.png`. The golden task also writes `dist/hud-contact-sheet.png` (six key states) and
`dist/hud-contact-sheet-all.png`.

### 11.3 Emulator (`emulator-desktop`)

- `:emulator-desktop:run` (or `uv run python -m edith_tools.commands.h emulator ARGS`):
  - window: `--connect ws://HOST:7400/v1/ws --token T [--mono] [--heading DEG]` (default URL uses
    `EDITH_PORT_BASE`); 1280×480 SBS or 640×480 mono.
  - `--headless [--duration 10] [--out DIR] [--min-snapshots 15]`: connect and render a snapshot every
    500 ms; exit 0 when ≥15 snapshots rendered.
  - `--replay FILE.jsonl [--out DIR] [--eye-only]`: no companion; each line is a HudState, a
    `hud.state` envelope or `{"state": …, "since_ms": n}`; writes `frame_NNNN.{eye,sbs}.png`.
    `h replay-goldens` replays the D3c goldens into `runs/hud/replay/`.
- The emulator runs the APK's `HudSession`, `CompanionLink` and `InputFsm` (role `emulator`, no mic:
  PTT sends `voice.session.start|stop` without audio). Keys become raw touches for `InputFsm`, so
  timing, `gesture_seq` and `ctx` (captured at the first DOWN from the last drawn frame, C101) are
  the shipped code's.
- **Keys:** Space hold = one pointer held (`ptt_down{held_ms}` after 300 ms, `ptt_up` on release);
  `H` hold = two pointers held (`two_finger_hold{duration_ms}` on release, progress ring); `T` tap,
  `D` double tap, `X` triple tap (STOP) as quick taps; `[` / `]` slide back / fwd and PageDown /
  PageUp slide down / up as 120 px drags; Backspace back; ←/→ head yaw ±5° (`head.pose` 10 Hz,
  source `scripted`); `M` toggles SBS/mono.

### 11.4 Glasses input contract (GLS-2, GLS-3)

- `voice.session.stop.reason` from the glasses: `up` (release, or a toggle tapped off), `key_up` (BT key)
  and `cap` (8 s in every PTT mode; `max_press_ms`) end a press normally, and the utterance is used.
  Every other reason aborts the press, and its audio must be dropped: `second_pointer`, `slide`,
  `cancel` (ACTION_CANCEL), `redown`, `wear`, `pause`, `link` (socket lost), `mic_error` (the mic
  failed to open after the session started), `key_lost` (a BT DOWN
  >1 s after an unanswered DOWN), and `early_up` (a tick that ran before a queued UP opened PTT; the
  UP's own time says it was a tap, and the tap is still classified). The glasses stop sending audio
  at once and drop the pre-roll ring. `InputFsm.SUBMIT_REASONS` is the source of truth.
- A press that gained a second finger after PTT opened never yields `two_finger_hold`.
- A lost BT key-up is closed by the cap. Touch PTT is blocked only while a BT session is open.
