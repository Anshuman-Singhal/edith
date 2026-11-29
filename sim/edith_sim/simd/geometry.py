"""Camera geometry for simd (sim spec §4). The camera rotation is ``edith_common.camera``, the
same one companion ``perception/geo.py`` uses (tested in D8). World frame is ENU with the
ground plane at u = 0 (home level, flat site).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from edith_common.camera import cam_R
from edith_common.geo import Origin, lla_to_enu


@dataclass(frozen=True)
class Pose:
    """True vehicle pose sample. ``rel_alt_m`` = height above home (GLOBAL_POSITION_INT)."""

    t: float
    lat: float
    lon: float
    alt_msl_m: float
    rel_alt_m: float
    roll_deg: float = 0.0
    pitch_deg: float = 0.0
    yaw_deg: float = 0.0


def lerp_pose(a: Pose, b: Pose, t: float) -> Pose:
    if b.t <= a.t:
        return b
    f = min(1.0, max(0.0, (t - a.t) / (b.t - a.t)))
    dy = (b.yaw_deg - a.yaw_deg + 180.0) % 360.0 - 180.0

    def m(x, y):
        return x + (y - x) * f

    return Pose(t, m(a.lat, b.lat), m(a.lon, b.lon), m(a.alt_msl_m, b.alt_msl_m),
                m(a.rel_alt_m, b.rel_alt_m), m(a.roll_deg, b.roll_deg),
                m(a.pitch_deg, b.pitch_deg), (a.yaw_deg + dy * f) % 360.0)


def intrinsics(w: int, h: int, hfov_deg: float) -> dict:
    f = (w / 2) / math.tan(math.radians(hfov_deg) / 2)
    return {"fx": f, "fy": f, "cx": w / 2, "cy": h / 2}


class View:
    """A camera view: R = world(ENU) ← optical, centre C (e, n, h), K."""

    def __init__(self, e: float, n: float, h: float, R: np.ndarray, K: dict, w: int, h_px: int):
        self.C = np.array([e, n, h], dtype=float)
        self.R = R
        self.k = K
        self.Km = np.array([[K["fx"], 0, K["cx"]], [0, K["fy"], K["cy"]], [0, 0, 1.0]])
        self.w, self.h = w, h_px

    @classmethod
    def from_pose(cls, pose: Pose, origin: Origin, gimbal: str, g_pitch: float, g_yaw: float,
                  K: dict, w: int, h: int) -> View:
        e, n, _ = lla_to_enu(pose.lat, pose.lon, pose.alt_msl_m, origin)
        R = cam_R(gimbal, pose.yaw_deg, pose.pitch_deg, pose.roll_deg, g_pitch, g_yaw)
        return cls(e, n, pose.rel_alt_m, R, K, w, h)

    def project(self, pts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """World points (N, 3) → pixels (N, 2) and optical depth z (N,)."""
        pc = (np.asarray(pts, float) - self.C) @ self.R
        z = pc[:, 2]
        zs = np.where(z > 1e-6, z, np.nan)
        uv = np.column_stack([self.k["fx"] * pc[:, 0] / zs + self.k["cx"],
                              self.k["fy"] * pc[:, 1] / zs + self.k["cy"]])
        return uv, z

    def ground_homography(self) -> np.ndarray:
        """3×3 H mapping ground (e, n, 1) → image (u, v, 1)."""
        e, n, h = self.C
        h = max(h, 0.3)  # a camera on the ground still sits above it; keeps H non-singular
        T = np.array([[1.0, 0, -e], [0, 1, -n], [0, 0, -h]])
        return self.Km @ self.R.T @ T

    def ray_up(self, u: np.ndarray, v: np.ndarray) -> np.ndarray:
        """World-z component of the (unnormalised) ray through pixel (u, v)."""
        a = self.R[2]
        return (a[0] * (u - self.k["cx"]) / self.k["fx"] + a[1] * (v - self.k["cy"]) / self.k["fy"]
                + a[2])

    def right_horizontal(self) -> np.ndarray:
        r = self.R[:, 0].copy()
        r[2] = 0.0
        nr = np.linalg.norm(r)
        return r / nr if nr > 1e-9 else np.array([1.0, 0, 0])
