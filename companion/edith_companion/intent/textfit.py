"""Measured text fit on the bundled B612-Bold (hud §3, C65, C102).

Pillow is used for the D4 checks; D11 repeats them with Skia. The font is found through
`EDITH_B612_TTF`, then by searching the repo (WS-H bundles it under glasses/hud-core/), then
the gitignored `models/fonts/`.
"""

from __future__ import annotations

import os
from functools import cache
from pathlib import Path

READBACK_MAX_PX = 490  # card rows A/B at 20 px
BANNER_ROW1_MAX_PX = 470  # at 28 px, 32 px tier glyph reserved separately
BANNER_ROW2_MAX_PX = 400  # at 20 px, including the `+N` queue at the right end
ROW_PX = {"row1": 28, "row2": 20, "card": 20}
QUEUE_GLYPH_PX = 20  # each tier glyph in the `+N ◆▲` indicator is a vector path, ~1 em at 20 px

ALERT_LABELS_BEARING = ["PERSON", "VEHICLE", "GEOFENCE", "TEAMMATE"]
ALERT_LABELS_PLAIN = (
    [f"D{n} LINK" for n in range(1, 5)] + ["TAK LINK"] + [f"D{n} BATT" for n in range(1, 5)]
    + [f"D{n} TASK" for n in range(1, 5)]
)
FLOOD_LABELS = [f"{n} NEW" for n in range(2, 21)]


def _repo_root() -> Path:
    p = Path(__file__).resolve()
    for parent in p.parents:
        if (parent / "pyproject.toml").exists() and (parent / "docs").is_dir():
            return parent
    return p.parents[3]


@cache
def find_b612_bold() -> Path | None:
    env = os.environ.get("EDITH_B612_TTF")
    if env and Path(env).is_file():
        return Path(env)
    root = _repo_root()
    for base in (root / "glasses", root / "models" / "fonts", root / "data" / "fonts"):
        if base.is_dir():
            hits = sorted(base.rglob("B612-Bold.ttf"))
            if hits:
                return hits[0]
    return None


@cache
def _font(size_px: int):
    from PIL import ImageFont

    path = find_b612_bold()
    if path is None:
        raise FileNotFoundError("B612-Bold.ttf not found (set EDITH_B612_TTF)")
    return ImageFont.truetype(str(path), size_px)


def width_px(text: str, size_px: int) -> float:
    return float(_font(size_px).getlength(text))


def banner_row1(label: str, rel_bearing_deg: float | None, range_m: float | None,
                ce_m: float | None = None) -> str:
    """Glasses-side composition `label · <clock> · ~<range>` (interfaces §4, C65)."""
    from edith_common.geo import clock_hour, range_label

    if rel_bearing_deg is None or range_m is None:
        return label
    return f"{label} · {clock_hour(rel_bearing_deg)} o'clock · {range_label(range_m, ce_m)}"


def queue_suffix_px(n: int, size_px: int = 20) -> float:
    """`+N` text plus up to two tier glyphs (drawn as vector paths)."""
    return width_px(f"  +{n} ", size_px) + 2 * QUEUE_GLYPH_PX
