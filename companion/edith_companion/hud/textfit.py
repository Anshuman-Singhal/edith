"""Measured text fit on the bundled B612-Bold (hud.md §3, C65, C102: width by measurement, never
by count). The one implementation for the projector (D3c) and the D4 intent/readback checks.

Font lookup: env `EDITH_B612_TTF`, then `glasses/**/B612-Bold.ttf`, then `models/fonts/`, then
`data/fonts/`. Without a font (or without Pillow) widths fall back to a per-glyph estimate of
0.62 em (B612-Bold averages ≈0.46–0.55 em on HUD strings; its widest caps reach ≈0.65 em), so
the companion never crashes; the estimate is not a guarantee, which is why the width tests
require the real font. `has_font()` tells tests which path ran.
"""

from __future__ import annotations

import os
from functools import cache
from pathlib import Path

ELLIPSIS = "…"
_REPO = Path(__file__).resolve().parents[3]
_FALLBACK_EM = 0.62

# hud.md §3 budgets (px) at the row's font size.
ROW1_PX, ROW1_MAX = 28, 470          # 32 px tier glyph reserved separately
ROW2_BUDGET = 400                    # row-2 text + the `+N ◆▲` queue at its right end
QUEUE_GLYPH_PX = 20                  # each tier glyph in the queue is a vector path, ~1 em
QUEUE_RESERVE_PX = 100               # ≥ queue_suffix_px(99) (tested)
ROW2_PX, ROW2_MAX = 20, ROW2_BUDGET - QUEUE_RESERVE_PX
ROW3_PX, ROW3_MAX = 20, 490
CARD_PX, CARD_MAX = 20, 490          # card readback rows A/B
LABEL_PX, LABEL_MAX = 28, 160
INSET_LABEL_PX, INSET_LABEL_MAX = 16, 170

# Banner labels the D4 sweep covers (C102).
ALERT_LABELS_BEARING = ["PERSON", "VEHICLE", "GEOFENCE", "TEAMMATE"]
ALERT_LABELS_PLAIN = (
    [f"D{n} LINK" for n in range(1, 5)] + ["TAK LINK"] + [f"D{n} BATT" for n in range(1, 5)]
    + [f"D{n} TASK" for n in range(1, 5)]
)
FLOOD_LABELS = [f"{n} NEW" for n in range(2, 21)]


def font_path() -> Path | None:
    env = os.environ.get("EDITH_B612_TTF")
    if env and Path(env).is_file():
        return Path(env)
    for base in (_REPO / "glasses", _REPO / "models" / "fonts", _REPO / "data" / "fonts"):
        if base.is_dir():
            hits = sorted(base.rglob("B612-Bold.ttf"))
            if hits:
                return hits[0]
    return None


@cache
def _font(px: int):
    path = font_path()
    if path is None:
        return None
    try:
        from PIL import ImageFont
    except ImportError:  # pragma: no cover - Pillow is a workspace dependency
        return None
    return ImageFont.truetype(str(path), px)


def has_font() -> bool:
    return _font(20) is not None


def width_px(text: str, px: int) -> float:
    """Rendered width of `text` at `px`: max(advance, ink bbox right edge)."""
    if not text:
        return 0.0
    f = _font(px)
    if f is None:
        return len(text) * px * _FALLBACK_EM
    adv = float(f.getlength(text))
    bbox = f.getbbox(text)
    return max(adv, float(bbox[2]))


def fits(text: str, px: int, max_px: float) -> bool:
    return width_px(text, px) <= max_px


def fit(text: str, px: int, max_px: float) -> str:
    """`text` if it fits, else tail-ellipsized (`…`) to the longest prefix that fits."""
    if fits(text, px, max_px):
        return text
    lo, hi = 0, len(text)
    while lo < hi:  # longest prefix p with prefix + … fitting
        mid = (lo + hi + 1) // 2
        if fits(text[:mid].rstrip() + ELLIPSIS, px, max_px):
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + ELLIPSIS


def banner_row1(label: str, rel_bearing_deg: float | None, range_m: float | None,
                ce_m: float | None = None) -> str:
    """Glasses-side composition `label · <clock> · ~<range>` (interfaces §4, C65)."""
    from edith_common.geo import clock_hour, range_label

    if rel_bearing_deg is None or range_m is None:
        return label
    return f"{label} · {clock_hour(rel_bearing_deg)} o'clock · {range_label(range_m, ce_m)}"


def queue_suffix_px(n: int, px: int = ROW2_PX) -> float:
    """`+N` text plus up to two tier glyphs (drawn as vector paths)."""
    return width_px(f"  +{n} ", px) + 2 * QUEUE_GLYPH_PX
