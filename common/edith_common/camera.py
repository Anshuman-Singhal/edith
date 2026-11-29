"""Camera rotation and ground↔pixel projection (sim spec §4), shared by simd (renders),
gt_detector (clutter projection) and companion perception (geolocation). Pure geometry: no
truth flows through here.

- World frame: ENU metres from the scenario origin; the ground is the home-elevation plane
  z = 0 and the camera sits at z = h = ``rel_alt_m``.
- Optical frame: x right, y down, z forward.
- ``gimbal.mode = stabilized`` (default): camera pitch is relative to the horizon, camera yaw is
  body yaw + gimbal yaw, body roll/pitch are ignored. ``body_fixed``: the gimbal angles are
  relative to the body and the body attitude (yaw, pitch, roll) applies.
"""

from __future__ import annotations

import math

import numpy as np

from .geo import Origin, lla_to_enu

__all__ = ["M_NED_TO_ENU", "axes_ned", "c_nb", "cam_R", "cam_R_from_meta", "centre_from_meta",
           "world_to_pixel"]

M_NED_TO_ENU = np.array([[0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, -1.0]])


def axes_ned(yaw_deg: float, pitch_deg: float, roll_deg: float = 0.0) -> np.ndarray:
    """Columns (right, down, forward) of a camera with the given yaw/pitch/roll, in NED."""
    y, p, r = (math.radians(a) for a in (yaw_deg, pitch_deg, roll_deg))
    f = np.array([math.cos(y) * math.cos(p), math.sin(y) * math.cos(p), -math.sin(p)])
    r0 = np.array([-math.sin(y), math.cos(y), 0.0])
    d0 = np.cross(f, r0)
    rr = math.cos(r) * r0 + math.sin(r) * d0
    dd = -math.sin(r) * r0 + math.cos(r) * d0
    return np.column_stack([rr, dd, f])


def c_nb(yaw_deg: float, pitch_deg: float, roll_deg: float) -> np.ndarray:
    """Body (FRD) → NED direction cosine matrix, Rz(yaw)·Ry(pitch)·Rx(roll)."""
    y, p, r = (math.radians(a) for a in (yaw_deg, pitch_deg, roll_deg))
    cz, sz, cy, sy = math.cos(y), math.sin(y), math.cos(p), math.sin(p)
    cx, sx = math.cos(r), math.sin(r)
    rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1.0]])
    ry = np.array([[cy, 0, sy], [0, 1.0, 0], [-sy, 0, cy]])
    rx = np.array([[1.0, 0, 0], [0, cx, -sx], [0, sx, cx]])
    return rz @ ry @ rx


def cam_R(mode: str, body_yaw: float, body_pitch: float, body_roll: float,
          gimbal_pitch: float, gimbal_yaw: float = 0.0) -> np.ndarray:
    """R = world(ENU) ← camera(optical) for a gimbal ``mode`` (stabilized | body_fixed)."""
    if mode == "body_fixed":
        r_ned = c_nb(body_yaw, body_pitch, body_roll) @ axes_ned(gimbal_yaw, gimbal_pitch)
    else:
        r_ned = axes_ned(body_yaw + gimbal_yaw, gimbal_pitch)
    return M_NED_TO_ENU @ r_ned


def cam_R_from_meta(meta: dict) -> np.ndarray:
    """R from a FrameMeta dict (``pose_est`` attitude + ``gimbal``)."""
    pe, g = meta["pose_est"], meta.get("gimbal") or {}
    return cam_R(g.get("mode", "stabilized"), float(pe["yaw_deg"]),
                 float(pe.get("pitch_deg", 0.0)), float(pe.get("roll_deg", 0.0)),
                 float(g.get("pitch_deg", -60.0)), float(g.get("yaw_deg", 0.0)))


def centre_from_meta(meta: dict, origin: Origin) -> np.ndarray:
    """Camera centre (e, n, h above home) from a FrameMeta dict."""
    pe = meta["pose_est"]
    e, n, _ = lla_to_enu(pe["lat"], pe["lon"], pe.get("alt_msl_m", origin.alt_msl_m), origin)
    return np.array([e, n, float(meta.get("rel_alt_m", pe.get("alt_agl_m", 0.0)))])


def world_to_pixel(R: np.ndarray, C: np.ndarray, fx: float, fy: float, cx: float, cy: float,
                   e: float, n: float, z: float = 0.0) -> tuple[float, float, float] | None:
    """World point → (u, v, distance) for a pinhole camera, or None if behind it."""
    pc = R.T @ (np.array([e, n, z]) - C)
    if pc[2] <= 1e-6:
        return None
    return (float(fx * pc[0] / pc[2] + cx), float(fy * pc[1] / pc[2] + cy),
            float(np.linalg.norm(pc)))
