"""Six in-house sprites, drawn procedurally (CC0, no image files): ``person``, ``soldier``
(teammates, C52), ``sedan``, ``pickup``, ``deer``, ``cow``.

``billboard`` sprites are side views drawn on a vertical quad facing the camera (people and
animals); ``decal`` sprites are top-down roof images drawn on the roof plane of a box whose
sides are filled with ``side_bgr`` (vehicles). Sizes are metres (length, width, height).
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache

import cv2
import numpy as np


@dataclass(frozen=True)
class Sprite:
    name: str
    kind: str          # billboard | decal
    L: float
    W: float
    H: float
    rgba: np.ndarray
    side_bgr: tuple[int, int, int] = (0, 0, 0)


def _canvas(w: int, h: int) -> np.ndarray:
    return np.zeros((h, w, 4), np.uint8)


def _person(shirt, pants, skin=(120, 150, 200), helmet=None) -> np.ndarray:
    c = _canvas(32, 96)
    a = (255,)
    cv2.rectangle(c, (9, 54), (14, 95), (*pants, *a), -1)     # legs
    cv2.rectangle(c, (17, 54), (22, 95), (*pants, *a), -1)
    cv2.rectangle(c, (7, 22), (24, 58), (*shirt, *a), -1)      # torso
    cv2.rectangle(c, (3, 24), (7, 52), (*shirt, *a), -1)       # arms
    cv2.rectangle(c, (24, 24), (28, 52), (*shirt, *a), -1)
    cv2.circle(c, (16, 12), 9, (*skin, *a), -1)               # head
    if helmet:
        cv2.ellipse(c, (16, 9), (10, 7), 0, 180, 360, (*helmet, *a), -1)
    return c


def _quadruped(body, belly, legs=None) -> np.ndarray:
    c = _canvas(96, 64)
    a = (255,)
    legs = legs or body
    for x in (18, 26, 66, 74):
        cv2.rectangle(c, (x, 34), (x + 4, 63), (*legs, *a), -1)
    cv2.ellipse(c, (46, 30), (32, 13), 0, 0, 360, (*body, *a), -1)
    cv2.ellipse(c, (46, 38), (24, 5), 0, 0, 360, (*belly, *a), -1)
    cv2.line(c, (74, 24), (84, 8), (*body, *a), 7)              # neck
    cv2.ellipse(c, (88, 8), (7, 5), 0, 0, 360, (*body, *a), -1)  # head
    return c


def _vehicle_roof(paint, glass=(60, 50, 40), bed=False) -> np.ndarray:
    c = _canvas(64, 160)            # length along -y (front at top)
    a = (255,)
    cv2.rectangle(c, (2, 2), (61, 157), (*paint, *a), -1)
    cv2.rectangle(c, (8, 30), (55, 48), (*glass, *a), -1)       # windshield
    if bed:
        cv2.rectangle(c, (8, 50), (55, 82), (*paint, *a), -1)   # cab roof
        cv2.rectangle(c, (8, 84), (55, 88), (*glass, *a), -1)   # rear window
        cv2.rectangle(c, (6, 92), (57, 154), tuple(int(x * 0.6) for x in paint) + a, -1)  # bed
    else:
        cv2.rectangle(c, (8, 50), (55, 112), tuple(min(255, int(x * 1.1)) for x in paint) + a, -1)
        cv2.rectangle(c, (8, 114), (55, 128), (*glass, *a), -1)
    return c


@cache
def sprites() -> dict[str, Sprite]:
    return {
        "person": Sprite("person", "billboard", 0.4, 0.5, 1.75,
                         _person((40, 40, 170), (110, 70, 40))),
        "soldier": Sprite("soldier", "billboard", 0.4, 0.55, 1.8,
                          _person((70, 104, 96), (64, 92, 88), helmet=(52, 80, 72))),
        "sedan": Sprite("sedan", "decal", 4.6, 1.8, 1.45, _vehicle_roof((150, 60, 30)),
                        (110, 44, 22)),
        "pickup": Sprite("pickup", "decal", 5.6, 2.0, 1.9, _vehicle_roof((205, 205, 210), bed=True),
                         (150, 150, 156)),
        "deer": Sprite("deer", "billboard", 1.6, 1.7, 1.1, _quadruped((52, 92, 140), (170, 200, 220))),
        "cow": Sprite("cow", "billboard", 2.2, 2.3, 1.45, _quadruped((30, 30, 30), (230, 230, 230))),
    }


DEFAULT_BY_CLS = {"person": "person", "vehicle": "pickup", "animal": "deer"}


def for_entity(cls: str, sprite: str | None) -> Sprite:
    s = sprites()
    if sprite in s:
        return s[sprite]
    return s[DEFAULT_BY_CLS.get(cls, "person")]
