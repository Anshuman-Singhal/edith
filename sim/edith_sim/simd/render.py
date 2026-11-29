"""Analytic ground truth and the synthetic renderer (sim spec §4, C93).

``truth_objects`` is pure geometry (no pixels) and is used both with video on and off, so
FrameTruth is identical either way. ``Renderer`` warps the basemap through the ground-plane
homography, draws the sprites (painter's order, shadows), adds sensor noise and — test only —
a frame-ID barcode. The basemap is opened lazily on the first ``render`` call, so a camera with
``video: off`` never loads one.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

import cv2
import numpy as np
from edith_common.geo import enu_to_lla

from edith_sim.simd.basemap import SKY_BGR, Basemap
from edith_sim.simd.geometry import View
from edith_sim.simd.sprites import Sprite

SUN = np.array([0.45, -0.35])  # shadow offset per metre of height (e, n)


@dataclass
class WorldObj:
    entity_id: str
    cls: str
    e: float
    n: float
    heading_deg: float
    sprite: Sprite


@dataclass
class Seen:
    obj: WorldObj
    bbox: tuple[float, float, float, float]   # x0, y0, x1, y1 px, unclipped
    visible_frac: float
    range_m: float
    depth: float
    pts3: np.ndarray                           # billboard quad (4) or box corners (8)
    uv: np.ndarray


def _geometry(o: WorldObj, view: View) -> np.ndarray:
    s, c = o.sprite, np.array([o.e, o.n, 0.0])
    if s.kind == "billboard":
        r = view.right_horizontal() * (s.W / 2)
        top = np.array([0, 0, s.H])
        return np.array([c - r + top, c + r + top, c + r, c - r])
    h = math.radians(o.heading_deg)
    f = np.array([math.sin(h), math.cos(h), 0.0]) * (s.L / 2)
    r = np.array([math.cos(h), -math.sin(h), 0.0]) * (s.W / 2)
    top = np.array([0, 0, s.H])
    base = [c + f - r, c + f + r, c - f + r, c - f - r]   # FL FR RR RL
    return np.array([p + top for p in base] + base)


def truth_objects(view: View, objs: list[WorldObj], max_range_m: float) -> list[Seen]:
    out = []
    W, H = view.w, view.h
    for o in objs:
        pts = _geometry(o, view)
        centre = np.array([o.e, o.n, o.sprite.H / 2])
        rng = float(np.linalg.norm(centre - view.C))
        if rng > max_range_m:
            continue
        uv, z = view.project(pts)
        if np.any(z <= 0.5):
            continue
        x0, y0 = uv.min(axis=0)
        x1, y1 = uv.max(axis=0)
        area = max(1e-9, (x1 - x0) * (y1 - y0))
        cx0, cy0, cx1, cy1 = max(0.0, x0), max(0.0, y0), min(float(W), x1), min(float(H), y1)
        if cx1 <= cx0 or cy1 <= cy0:
            continue
        vis = (cx1 - cx0) * (cy1 - cy0) / area
        out.append(Seen(o, (float(x0), float(y0), float(x1), float(y1)), min(1.0, vis), rng,
                        float((centre - view.C) @ view.R[:, 2]), pts, uv))
    return out


def truth_records(seen: list[Seen], w: int, h: int, origin) -> list[dict]:
    recs = []
    for s in seen:
        x0, y0, x1, y1 = s.bbox
        x0, y0, x1, y1 = max(0.0, x0), max(0.0, y0), min(float(w), x1), min(float(h), y1)
        lat, lon, _ = enu_to_lla(s.obj.e, s.obj.n, 0.0, origin)
        recs.append({"entity_id": s.obj.entity_id, "cls": s.obj.cls,
                     "bbox_norm": [round(x0 / w, 6), round(y0 / h, 6),
                                   round((x1 - x0) / w, 6), round((y1 - y0) / h, 6)],
                     "visible_frac": round(s.visible_frac, 4), "range_m": round(s.range_m, 2),
                     "lat": round(lat, 8), "lon": round(lon, 8)})
    return recs


# ------------------------------------------------------------------------ pixels -------------

def _roi(quad: np.ndarray, w: int, h: int):
    x0, y0 = np.floor(quad.min(axis=0)).astype(int)
    x1, y1 = np.ceil(quad.max(axis=0)).astype(int)
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(w, x1 + 1), min(h, y1 + 1)
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def _warp_rgba(img: np.ndarray, rgba: np.ndarray, dst_quad: np.ndarray) -> None:
    roi = _roi(dst_quad, img.shape[1], img.shape[0])
    if roi is None:
        return
    x0, y0, x1, y1 = roi
    sh, sw = rgba.shape[:2]
    src = np.float32([[0, 0], [sw, 0], [sw, sh], [0, sh]])
    M = cv2.getPerspectiveTransform(src, np.float32(dst_quad - [x0, y0]))
    warped = cv2.warpPerspective(rgba, M, (x1 - x0, y1 - y0), flags=cv2.INTER_LINEAR,
                                 borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0))
    a = warped[..., 3:4].astype(np.float32) / 255.0
    sub = img[y0:y1, x0:x1]
    sub[:] = (sub * (1 - a) + warped[..., :3] * a).astype(np.uint8)


def _shadow(img: np.ndarray, view: View, o: WorldObj) -> None:
    s = o.sprite
    h = math.radians(o.heading_deg)
    f = np.array([math.sin(h), math.cos(h)]) * (s.L / 2)
    r = np.array([math.cos(h), -math.sin(h)]) * (s.W / 2 if s.kind == "decal" else 0.25)
    off = SUN * s.H
    c = np.array([o.e, o.n])
    fp = [c + off * k + d for k, d in ((1, f - r), (1, f + r), (0, -f + r), (0, -f - r))]
    uv, z = view.project(np.column_stack([np.array(fp), np.zeros(4)]))
    if np.any(z <= 0.5):
        return
    roi = _roi(uv, img.shape[1], img.shape[0])
    if roi is None:
        return
    x0, y0, x1, y1 = roi
    mask = np.zeros((y1 - y0, x1 - x0), np.uint8)
    cv2.fillConvexPoly(mask, np.round(uv - [x0, y0]).astype(np.int32), 1)
    sub = img[y0:y1, x0:x1]
    sub[mask > 0] = (sub[mask > 0] * 0.55).astype(np.uint8)


def draw_object(img: np.ndarray, view: View, s: Seen) -> None:
    sp = s.obj.sprite
    _shadow(img, view, s.obj)
    if sp.kind == "billboard":
        _warp_rgba(img, sp.rgba, s.uv)
        return
    hull = cv2.convexHull(np.round(s.uv).astype(np.int32))
    cv2.fillConvexPoly(img, hull, sp.side_bgr, lineType=cv2.LINE_AA)
    _warp_rgba(img, sp.rgba, s.uv[:4])


BARCODE_BITS = 32


def barcode_block(h: int) -> int:
    return max(12, h // 45)


def draw_barcode(img: np.ndarray, frame_id: int) -> None:
    """Test-only: start bits 1,0 then 32 bits of frame_id (MSB first) as s×s blocks."""
    s = barcode_block(img.shape[0])
    bits = [1, 0] + [(frame_id >> (BARCODE_BITS - 1 - i)) & 1 for i in range(BARCODE_BITS)]
    for i, b in enumerate(bits):
        img[0:s, i * s:(i + 1) * s] = 255 if b else 0


def read_barcode(img: np.ndarray) -> int | None:
    s = barcode_block(img.shape[0])
    g = img[..., 1] if img.ndim == 3 else img
    q = max(1, s // 4)

    def bit(i: int) -> int:
        c = i * s + s // 2
        return int(g[s // 2 - q:s // 2 + q, c - q:c + q].mean() > 128)

    if bit(0) != 1 or bit(1) != 0:
        return None
    v = 0
    for i in range(BARCODE_BITS):
        v = (v << 1) | bit(2 + i)
    return v


class Renderer:
    def __init__(self, w: int, h: int, basemap: Callable[[], Basemap], seed: int = 0,
                 noise_sigma: float = 3.0):
        self.w, self.h = w, h
        self._bm_fn = basemap
        self._bm: Basemap | None = None
        self._fill: tuple | None = None
        self.frames = 0
        rng = np.random.default_rng(seed)
        self._noise = []
        if noise_sigma > 0:
            for _ in range(3):
                nz = rng.normal(0, noise_sigma, (h, w, 1)).astype(np.float32)
                nz = np.repeat(nz, 3, axis=2) + rng.normal(0, noise_sigma / 3, (h, w, 3))
                self._noise.append((np.clip(nz, 0, 255).astype(np.uint8),
                                    np.clip(-nz, 0, 255).astype(np.uint8)))
            yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
            rr = ((xx - w / 2) ** 2 + (yy - h / 2) ** 2) / ((w / 2) ** 2 + (h / 2) ** 2)
            self._vig = np.repeat((28 * rr ** 2)[..., None], 3, axis=2).astype(np.uint8)
        else:
            self._vig = None

    @property
    def basemap(self) -> Basemap:
        if self._bm is None:
            self._bm = self._bm_fn()
        return self._bm

    def render(self, view: View, seen: list[Seen], barcode_id: int | None = None,
               boxes: bool = False) -> np.ndarray:
        bm = self.basemap
        M = view.ground_homography() @ bm.A
        if self._fill is None:
            self._fill = tuple(float(c) for c in bm.img[::16, ::16].reshape(-1, 3).mean(axis=0))
        img = cv2.warpPerspective(bm.img, M, (self.w, self.h), flags=cv2.INTER_LINEAR,
                                  borderMode=cv2.BORDER_CONSTANT, borderValue=self._fill)
        corners_u = np.array([0, self.w, 0, self.w], float)
        corners_v = np.array([0, 0, self.h, self.h], float)
        if np.any(view.ray_up(corners_u, corners_v) > -0.02):
            vv, uu = np.mgrid[0:self.h, 0:self.w].astype(np.float32)
            img[view.ray_up(uu, vv) > -0.02] = SKY_BGR
        for s in sorted(seen, key=lambda s: -s.depth):
            draw_object(img, view, s)
        if self._noise:
            pos, neg = self._noise[self.frames % len(self._noise)]
            cv2.add(img, pos, dst=img)
            cv2.subtract(img, neg, dst=img)
            cv2.subtract(img, self._vig, dst=img)
        if boxes:
            for s in seen:
                x0, y0, x1, y1 = (int(round(v)) for v in s.bbox)
                cv2.rectangle(img, (x0, y0), (x1, y1), (0, 255, 255), 1)
        if barcode_id is not None:
            draw_barcode(img, barcode_id)
        self.frames += 1
        return img
