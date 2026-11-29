"""STK-16: every bearing helper stays in [0, 360) — `x % 360.0` can return 360.0."""

from __future__ import annotations

import math

from edith_common.geo import bearing_enu_deg, wrap360


def test_bearing_never_360():
    assert math.degrees(math.atan2(-1e-18, 1)) % 360.0 == 360.0   # the hazard
    assert bearing_enu_deg(-1e-18, 1) == 0.0
    assert wrap360(-1e-18) == 0.0 and wrap360(360.0) == 0.0 and wrap360(-90) == 270.0
    assert bearing_enu_deg(1, 0) == 90.0 and bearing_enu_deg(0, -1) == 180.0

