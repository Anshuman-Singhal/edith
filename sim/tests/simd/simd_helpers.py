"""Shared fixtures for the simd (D7) tests: a small camera, a hover pose and six sprites."""

from __future__ import annotations

from functools import cache

import cv2
from edith_common.geo import SCENARIO_ORIGIN, enu_to_lla
from edith_sim.scenario.model import Asset, Camera
from edith_sim.simd.basemap import procedural
from edith_sim.simd.geometry import Pose
from edith_sim.simd.render import WorldObj
from edith_sim.simd.sprites import sprites

cv2.setNumThreads(1)
ORIGIN = SCENARIO_ORIGIN


def pose_fn(e0=0.0, n0=-30.0, rel=60.0, yaw=10.0, vn=0.0):
    def at(t: float) -> Pose:
        lat, lon, alt = enu_to_lla(e0, n0 + vn * t, ORIGIN.alt_msl_m + rel, ORIGIN)
        return Pose(t, lat, lon, alt, rel, 0.0, 0.0, yaw)

    return at


def world(_t: float = 0.0) -> list[WorldObj]:
    s = sprites()
    return [WorldObj("veh-7", "vehicle", 10, 20, 30, s["pickup"]),
            WorldObj("car-2", "vehicle", -15, 30, 90, s["sedan"]),
            WorldObj("p-1", "person", -5, 15, 0, s["person"]),
            WorldObj("VIKING 1-2", "person", 0, 25, 0, s["soldier"]),
            WorldObj("deer-1", "animal", 15, 8, 0, s["deer"]),
            WorldObj("cow-1", "animal", -20, 10, 0, s["cow"])]


def asset(w=640, h=360, fps=10.0, **kw) -> Asset:
    return Asset(id="drone1", callsign="D1", instance=0, spawn={"e": 0, "n": 0},
                 camera=Camera(w=w, h=h, fps=fps, **kw))


@cache
def small_basemap():
    return procedural(seed=7, half_m=300.0)
