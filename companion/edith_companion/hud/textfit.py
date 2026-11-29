"""Measured text fit on the bundled B612-Bold (hud.md §3: width by measurement, never by count).

Font lookup matches WS-C's `intent/textfit.py` (D4): env `EDITH_B612_TTF`, then
`glasses/**/B612-Bold.ttf`, then `models/fonts/`, then `data/fonts/`. Without a font (or without Pillow) widths fall back to a
per-glyph estimate of 0.62 em (B612-Bold averages ≈0.46–0.55 em on HUD strings; its widest caps
reach ≈0.65 em), so the companion never crashes; the estimate is not a guarantee, which is why
the width tests require the real font. `has_font()` tells tests which path ran.
"""

from __future__ import annotations

import os
from functools import cache
from pathlib import Path

ELLIPSIS = "…"
_REPO = Path(__file__).resolve().parents[3]
_FALLBACK_EM = 0.62

# hud.md §3 budgets (px) at the row's font size.
ROW1_PX, ROW1_MAX = 28, 470
QUEUE_RESERVE_PX = 80     # `+N ◆▲` at the right end of row 2 (hud.md §3)
ROW2_PX, ROW2_MAX = 20, 400 - QUEUE_RESERVE_PX   # row-2 text + queue ≤ 400 px (as D4 tests)
ROW3_PX, ROW3_MAX = 20, 490
CARD_PX, CARD_MAX = 20, 490
LABEL_PX, LABEL_MAX = 28, 160
INSET_LABEL_PX, INSET_LABEL_MAX = 16, 170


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
