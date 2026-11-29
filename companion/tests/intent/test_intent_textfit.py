"""C102 / C65 measured-width checks on bundled B612-Bold with Pillow (hud §3)."""

from __future__ import annotations

import pytest
from edith_companion.intent import interpret
from edith_companion.intent.resolver import resolve
from edith_companion.hud.textfit import (
    ALERT_LABELS_BEARING,
    ALERT_LABELS_PLAIN,
    CARD_MAX,
    CARD_PX,
    FLOOD_LABELS,
    QUEUE_RESERVE_PX,
    ROW1_MAX,
    ROW1_PX,
    ROW2_BUDGET,
    ROW2_MAX,
    ROW2_PX,
    banner_row1,
    has_font,
    queue_suffix_px,
    width_px,
)
from intent_fixtures import load_jsonl, parse_ctx, resolve_ctx

pytestmark = pytest.mark.skipif(
    not has_font(),
    reason="B612-Bold.ttf not found: set EDITH_B612_TTF or bundle it under glasses/hud-core/",
)

RANGES = [float(m) for m in range(50, 1000, 50)] + [1000.0 + 100 * i for i in range(6)]


def _all_rows():
    rows = []
    for name in ("synthetic.jsonl", "moonshine_captured.jsonl"):
        for r in load_jsonl(name):
            text = r.get("asr_text") or r["text"]
            prof = "written" if "asr_text" in r else r["profile"]
            intent = interpret(text, prof, parse_ctx())
            if intent.result != "ok" or intent.parsed.kind != "command":
                continue
            for landed in (False, True):
                res = resolve(intent, resolve_ctx({a: landed for a in ("drone1", "drone2", "drone3", "drone4")}))
                if res.result == "ok":
                    rows += res.rows
    return rows


def test_every_readback_row_fits():
    rows = _all_rows()
    assert len(rows) > 600
    worst = max(rows, key=lambda t: width_px(t, CARD_PX))
    bad = [(t, round(width_px(t, CARD_PX))) for t in set(rows)
           if width_px(t, CARD_PX) > CARD_MAX]
    assert not bad, bad[:10]
    assert width_px(worst, CARD_PX) <= CARD_MAX


def test_banner_row1_sweep():
    """Every label × 12 clocks × all rounded ranges ≤470 px at 28 px (C102)."""
    worst = (0.0, "")
    n = 0
    for label in ALERT_LABELS_BEARING + FLOOD_LABELS:
        for hour in range(12):
            for rng in RANGES:
                row = banner_row1(label, hour * 30.0, rng)
                w = width_px(row, ROW1_PX)
                worst = max(worst, (w, row))
                n += 1
    for label in ALERT_LABELS_PLAIN:
        row = banner_row1(label, None, None)
        worst = max(worst, (width_px(row, ROW1_PX), row))
    assert n == (len(ALERT_LABELS_BEARING) + len(FLOOD_LABELS)) * 12 * 25
    assert worst[0] <= ROW1_MAX, worst


def test_banner_row1_composition():
    assert banner_row1("VEHICLE", 62.0, 400.0) == "VEHICLE · 2 o'clock · ~400 m"
    assert banner_row1("VEHICLE", 0.0, 1200.0) == "VEHICLE · 12 o'clock · 1.2 km"
    assert banner_row1("D2 LINK", None, None) == "D2 LINK"


# Representative companion row-2 templates (WS-H owns the real strings; see docs/requests/c.md).
ROW2_TEMPLATES = (
    [f"DRONE {d} · UNKNOWN · {s} s" for d in range(1, 5) for s in (1, 12, 59, 999)]
    + [f"VIKING 1-{t} · NO PLI {s} s" for t in (2, 3) for s in (30, 999)]
    + [f"D{d} · NO DATA {s} s · RTL {c} s" for d in range(1, 5) for s in (2, 99) for c in (5, 25)]
    + [f"D{d} · {b}% · RETURN ADVISED" for d in range(1, 5) for b in (9, 29)]
    + [f"D{d} · SEARCH COMPLETE" for d in range(1, 5)]
    + ["OUTBOX 999 · NO LINK 999 s", "D4 · 40 m TO FENCE"]
)


@pytest.mark.parametrize("queue", [0, 9, 99])
def test_banner_row2_with_queue(queue):
    for row in ROW2_TEMPLATES:
        w = width_px(row, ROW2_PX) + (queue_suffix_px(queue) if queue else 0)
        assert w <= ROW2_BUDGET, (row, queue, round(w))


def test_queue_reserve_covers_measured_suffix():
    """The projector fits row 2 at ROW2_MAX with a fixed queue reserve; the reserve must cover
    the widest measured `+N` suffix so both checks agree (one budget, hud §3)."""
    assert queue_suffix_px(99) <= QUEUE_RESERVE_PX
    assert ROW2_MAX + QUEUE_RESERVE_PX == ROW2_BUDGET
    assert all(width_px(r, ROW2_PX) <= ROW2_MAX for r in ROW2_TEMPLATES)
