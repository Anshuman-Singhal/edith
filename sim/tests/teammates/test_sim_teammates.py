"""Teammate sim: VIKING callsigns, m-s, EXERCISE, 2 s PLI / 120 s stale, waypoint walk."""

from __future__ import annotations

import pytest
from edith_common.geo import SCENARIO_ORIGIN, lla_to_enu
from edith_companion.tak import cot
from edith_sim.teammates import PLI_S, TeammateSim

SCN = {"origin": {"lat": 40.07, "lon": -88.63, "alt_msl": 210.0, "geoid_n_m": -33.0},
       "teammates": [
           {"callsign": "VIKING 1-2", "sprite": "person",
            "path": [{"t": 0, "e": -120, "n": 40}, {"t": 360, "e": -60, "n": 100}]},
           {"callsign": "VIKING 1-3", "path": [{"t": 0, "e": 90, "n": -60}]}]}


class _Clock:
    speed = 1.0

    def now_ms(self):
        return 1_795_000_000_000


def test_teammate_events():
    sim = TeammateSim(SCN, _Clock(), t0_ms=1_795_000_000_000)
    assert PLI_S == 2.0
    evs = sim.events(1_795_000_000_000 + 180_000)
    a, b = evs
    assert (a.uid, a.callsign, a.type, a.how) == ("EDITH-SIM-tm-2", "VIKING 1-2", "a-f-G-U-C", "m-s")
    assert b.uid == "EDITH-SIM-tm-3" and b.speed == 0.0
    assert a.remarks.startswith("EXERCISE") and b.remarks.startswith("EXERCISE")
    assert a.stale_ms - a.time_ms == 120_000
    e, n, _ = lla_to_enu(a.lat, a.lon, 210.0, SCENARIO_ORIGIN)
    assert (e, n) == (pytest.approx(-90, abs=0.01), pytest.approx(70, abs=0.01))
    assert a.speed == pytest.approx(0.2357, abs=1e-3) and a.course == pytest.approx(45.0)
    assert a.hae == pytest.approx(177.0, abs=0.01)
    # end of path: parked at the last waypoint
    e2, n2, _ = lla_to_enu(*[(x.lat, x.lon) for x in sim.events(1_795_000_000_000 + 999_000)][0],
                           210.0, SCENARIO_ORIGIN)
    assert (e2, n2) == (pytest.approx(-60, abs=0.01), pytest.approx(100, abs=0.01))
    assert cot.parse(cot.to_xml(a)).callsign == "VIKING 1-2"
