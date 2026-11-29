"""Basemaps for simd: a NAIP orthophoto mosaic when ``data/naip`` is prepared, else a seeded
procedural central-Illinois farmland texture (C93). D7 goldens and CI use the procedural one.

A basemap is a BGR image on an ENU grid: pixel (x, y) ↔ (e0 + x·mpp, n0 − y·mpp).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

REPO = Path(__file__).resolve().parents[3]
NAIP_DIR = REPO / "data" / "naip"
SKY_BGR = (235, 206, 170)


@dataclass
class Basemap:
    img: np.ndarray
    e0: float
    n0: float
    mpp: float
    source: str = "procedural"

    @property
    def A(self) -> np.ndarray:
        """Texture pixel (x, y, 1) → ground (e, n, 1)."""
        return np.array([[self.mpp, 0, self.e0], [0, -self.mpp, self.n0], [0, 0, 1.0]])


def _noise(rng: np.random.Generator, shape: tuple[int, int], cells: int) -> np.ndarray:
    small = rng.random((cells, cells)).astype(np.float32)
    return cv2.resize(small, (shape[1], shape[0]), interpolation=cv2.INTER_CUBIC)


def procedural(seed: int = 0, half_m: float = 1200.0, mpp: float = 0.6) -> Basemap:
    """Section-grid farmland: corn / soy / stubble / tilled fields, gravel section roads every
    ~800 m, a farmstead, tree lines and a woodlot. Pure function of (seed, half_m, mpp)."""
    rng = np.random.default_rng(seed)
    n = int(round(2 * half_m / mpp))
    e0 = n0 = -half_m
    img = np.zeros((n, n, 3), np.uint8)
    palette = [(62, 118, 74), (74, 140, 96), (112, 158, 190), (66, 88, 116), (84, 150, 150)]
    field = 200.0  # m
    k = int(math.ceil(2 * half_m / field))
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    for i in range(k):
        for j in range(k):
            col = np.array(palette[rng.integers(len(palette))], np.float32)
            col *= rng.uniform(0.9, 1.1)
            x0, y0 = int(i * field / mpp), int(j * field / mpp)
            x1, y1 = min(n, int((i + 1) * field / mpp)), min(n, int((j + 1) * field / mpp))
            img[y0:y1, x0:x1] = np.clip(col, 0, 255).astype(np.uint8)
    # crop rows (period ~3 m, alternating orientation per field) + low-frequency variation
    rows = np.where((xx // (field / mpp) + yy // (field / mpp)) % 2 == 0, xx, yy)
    stripe = 1.0 + 0.06 * np.sin(rows * (2 * math.pi * mpp / 3.0))
    shade = 0.82 + 0.3 * _noise(rng, (n, n), 24) + 0.08 * _noise(rng, (n, n), 160)
    img = np.clip(img.astype(np.float32) * (stripe * shade)[..., None], 0, 255).astype(np.uint8)

    def px(e: float, nn: float) -> tuple[int, int]:
        return int(round((e - e0) / mpp)), int(round((n0 + 2 * half_m - nn) / mpp))

    # woodlot + tree lines (dark canopy blobs)
    for _ in range(int(half_m / 6)):
        cx, cy = rng.uniform(-half_m, -half_m + 500), rng.uniform(200, 700)
        cv2.circle(img, px(cx, cy), int(rng.uniform(4, 9) / mpp), (40, 72, 38), -1)
    for line_n in (-420.0, 610.0):
        for e in np.arange(-half_m, half_m, 6.0):
            cv2.circle(img, px(e, line_n + rng.normal(0, 2)), int(rng.uniform(3, 6) / mpp),
                       (36, 66, 34), -1)
    # gravel section roads + a farm lane
    road = (150, 168, 176)
    for c in np.arange(-800.0 * math.floor(half_m / 800), half_m + 1, 800.0) - 150.0:
        cv2.line(img, px(-half_m, c), px(half_m, c), road, max(1, int(7 / mpp)))
        cv2.line(img, px(c, -half_m), px(c, half_m), road, max(1, int(7 / mpp)))
    cv2.line(img, px(-150, -150), px(-150, -60), (128, 146, 156), max(1, int(4 / mpp)))
    # farmstead west of launch
    for (be, bn, bw, bh, col) in ((-190, -95, 24, 14, (176, 180, 186)), (-160, -80, 12, 10, (60, 60, 150)),
                                  (-205, -70, 8, 8, (200, 200, 205)), (-175, -120, 30, 16, (140, 146, 150))):
        cv2.rectangle(img, px(be, bn + bh / 2), px(be + bw, bn - bh / 2), col, -1)
    grain = rng.normal(0, 4, (n, n, 1)).astype(np.float32)
    img = np.clip(img.astype(np.float32) + grain, 0, 255).astype(np.uint8)
    return Basemap(img, e0, n0 + 2 * half_m, mpp, "procedural")


def naip_available(root: Path = NAIP_DIR) -> bool:
    return (root / "site.json").exists() or any((root / "raw").glob("*.tif"))


def load_naip(origin, root: Path = NAIP_DIR) -> Basemap | None:
    """The prepared NAIP mosaic for ``origin`` (prepares it from ``raw/`` on first use)."""
    meta = root / "site.json"
    if not meta.exists() and any((root / "raw").glob("*.tif")):
        from edith_sim.simd.naip import prepare

        prepare(origin, root)
    if not meta.exists():
        return None
    m = json.loads(meta.read_text())
    if abs(m["origin"][0] - origin.lat) > 1e-6 or abs(m["origin"][1] - origin.lon) > 1e-6:
        return None
    img = cv2.imread(str(root / m["image"]), cv2.IMREAD_COLOR)
    if img is None:
        return None
    return Basemap(img, m["e0"], m["n0"], m["mpp"], "naip")


def load_basemap(origin, seed: int = 0, prefer_naip: bool = True, root: Path = NAIP_DIR) -> Basemap:
    """NAIP when ``data/naip`` exists and matches the scenario origin, else procedural (C93)."""
    if prefer_naip and naip_available(root):
        bm = load_naip(origin, root)
        if bm is not None:
            return bm
    return procedural(seed)
