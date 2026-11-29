"""Camera geometry for simd (sim spec §4). Same convention as companion ``perception/geo.py``
(tested in D8): stabilized gimbal = pitch relative to the horizon, yaw = body yaw + gimbal yaw,
body roll/pitch ignored; body_fixed = body attitude then gimbal angles. Optical frame x-right,
y-down, z-forward. World frame is ENU with the ground plane at u = 0 (home level, flat site).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from edith_common.geo import Origin, lla_to_enu

M_NED_TO_ENU = np.array([[0.0, 1, 0], [1, 0, 0], [0, 0, -1]])


def _axes_ned(yaw_deg: float, pitch_deg: float) -> np.ndarray:
    y, p = math.radians(yaw_deg), math.radians(pitch_deg)
    f = np.array([math.cos(y) * math.cos(p), math.sin(y) * math.cos(p), -math.sin(p)])
    r = np.array([-math.sin(y), math.cos(y), 0.0])
    return np.column_stack([r, np.cross(f, r), f])


def _c_nb(yaw_deg: float, pitch_deg: float, roll_deg: float) -> np.ndarray:
    y, p, r = (math.radians(a) for a in (yaw_deg, pitch_deg, roll_deg))
    cz, sz, cy, sy, cx, sx = math.cos(y), math.sin(y), math.cos(p), math.sin(p), math.cos(r), math.sin(r)
    rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1.0]])
    ry = np.array([[cy, 0, sy], [0, 1.0, 0], [-sy, 0, cy]])
    rx = np.array([[1.0, 0, 0], [0, cx, -sx], [0, sx, cx]])
    return rz @ ry @ rx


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
        if gimbal == "body_fixed":
            r_ned = _c_nb(pose.yaw_deg, pose.pitch_deg, pose.roll_deg) @ _axes_ned(g_yaw, g_pitch)
        else:
            r_ned = _axes_ned(pose.yaw_deg + g_yaw, g_pitch)
        return cls(e, n, pose.rel_alt_m, M_NED_TO_ENU @ r_ned, K, w, h)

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
