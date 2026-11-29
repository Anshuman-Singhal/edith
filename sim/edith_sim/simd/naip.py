"""NAIP basemap preparation (sim spec §4, C93).

``./edith fetch naip`` downloads the hash-pinned USDA NAIP quarter-quads listed in
``sim/data.lock.yaml`` into ``data/naip/raw/`` (public domain, 0.6 m, UTM zone 16N). ``prepare``
then resamples them onto the scenario's ENU grid (``data/naip/site.jpg`` + ``site.json``), which
``basemap.load_naip`` reads. Georeferencing comes from the lockfile rows' ``utm`` block
(``x0``, ``y0`` = upper-left corner, ``mpp``, ``zone``), copied from the Planetary Computer STAC
items' ``proj:transform``. UTM uses the Krüger series (sub-mm over this extent).
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import cv2
import numpy as np
import yaml
from edith_common.geo import enu_to_lla

from edith_sim.simd.basemap import NAIP_DIR

LOCK = Path(__file__).resolve().parents[2] / "data.lock.yaml"


def ll_to_utm(lat, lon, zone: int):
    """WGS-84 lat/lon (deg, scalars or arrays) → UTM (E, N) in metres, northern hemisphere."""
    a, f, k0 = 6378137.0, 1 / 298.257223563, 0.9996
    n = f / (2 - f)
    A = a / (1 + n) * (1 + n * n / 4 + n ** 4 / 64)
    al = (n / 2 - 2 * n * n / 3 + 5 * n ** 3 / 16, 13 * n * n / 48 - 3 * n ** 3 / 5, 61 * n ** 3 / 240)
    phi = np.radians(lat)
    lam = np.radians(np.asarray(lon) - (zone * 6 - 183))
    c = 2 * math.sqrt(n) / (1 + n)
    t = np.sinh(np.arctanh(np.sin(phi)) - c * np.arctanh(c * np.sin(phi)))
    xi = np.arctan2(t, np.cos(lam))
    eta = np.arctanh(np.sin(lam) / np.sqrt(1 + t * t))
    E = 500000 + k0 * A * (eta + sum(al[j] * np.cos(2 * (j + 1) * xi) * np.sinh(2 * (j + 1) * eta)
                                     for j in range(3)))
    N = k0 * A * (xi + sum(al[j] * np.sin(2 * (j + 1) * xi) * np.cosh(2 * (j + 1) * eta)
                           for j in range(3)))
    return E, N


def prepare(origin, root: Path = NAIP_DIR, half_m: float = 1200.0, mpp: float = 0.6,
            lock: Path = LOCK) -> Path | None:
    rows = (yaml.safe_load(lock.read_text()) or {}).get("artifacts") or []
    n = int(round(2 * half_m / mpp))
    out = np.zeros((n, n, 3), np.uint8)
    have = np.zeros((n, n), bool)
    # coarse ENU grid → UTM, upsampled (the mapping is near-affine over a few km)
    step = 64
    xs = np.arange(0, n + step, step, dtype=np.float64)
    gx, gy = np.meshgrid(xs, xs)
    e = -half_m + gx * mpp
    nn = half_m - gy * mpp
    lat = np.empty_like(e)
    lon = np.empty_like(e)
    for idx in np.ndindex(e.shape):
        lat[idx], lon[idx], _ = enu_to_lla(float(e[idx]), float(nn[idx]), origin.alt_msl_m, origin)
    used = []
    for r in rows:
        u = r.get("utm")
        tif = root.parent.parent / r["dest"] if not Path(r["dest"]).is_absolute() else Path(r["dest"])
        if not u or not tif.exists():
            continue
        E, N = ll_to_utm(lat, lon, int(u["zone"]))
        mx = ((E - u["x0"]) / u["mpp"]).astype(np.float32)
        my = ((u["y0"] - N) / u["mpp"]).astype(np.float32)
        mx = cv2.resize(mx, (len(xs) * step, len(xs) * step), interpolation=cv2.INTER_LINEAR)[:n, :n]
        my = cv2.resize(my, (len(xs) * step, len(xs) * step), interpolation=cv2.INTER_LINEAR)[:n, :n]
        img = cv2.imread(str(tif), cv2.IMREAD_COLOR)
        if img is None:
            continue
        h, w = img.shape[:2]
        inside = (mx >= 0) & (my >= 0) & (mx < w - 1) & (my < h - 1) & ~have
        if not inside.any():
            continue
        warped = cv2.remap(img, mx, my, cv2.INTER_AREA if mpp > u["mpp"] else cv2.INTER_LINEAR,
                           borderMode=cv2.BORDER_CONSTANT)
        out[inside] = warped[inside]
        have |= inside
        used.append(r["name"])
        del img
    if not used:
        return None
    out[~have] = out[have].mean(axis=0).astype(np.uint8)
    root.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(root / "site.jpg"), out, [cv2.IMWRITE_JPEG_QUALITY, 90])
    meta = {"image": "site.jpg", "e0": -half_m, "n0": half_m, "mpp": mpp,
            "origin": [origin.lat, origin.lon], "sources": used,
            "coverage": round(float(have.mean()), 4)}
    (root / "site.json").write_text(json.dumps(meta, indent=1))
    return root / "site.json"


def main(argv: list[str] | None = None) -> int:
    import argparse

    from edith_sim.scenario.model import load_scenario

    ap = argparse.ArgumentParser(prog="edith sim naip-prepare")
    ap.add_argument("--scenario", default="scenarios/demo_vignette.yaml")
    a = ap.parse_args(argv)
    p = prepare(load_scenario(a.scenario).origin.to_origin())
    print(p or "naip-prepare: no NAIP tiles in data/naip/raw (run ./edith fetch naip)")
    return 0 if p else 1


if __name__ == "__main__":
    raise SystemExit(main())
