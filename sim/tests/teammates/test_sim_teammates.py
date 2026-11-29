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


def test_teammate_uids_from_person_and_collisions_rejected():
    """STK-20: Person.uid wins; position-derived numbers that collide are an error."""
    sim = TeammateSim({"teammates": [
        {"callsign": "VIKING 1-3", "path": [{"t": 0, "e": 0, "n": 0}]},
        {"callsign": "SCOUT", "uid": "EDITH-SIM-scout", "path": [{"t": 0, "e": 5, "n": 0}]}]},
        _Clock(), t0_ms=1_795_000_000_000)
    assert [e.uid for e in sim.events(1_795_000_000_000)] == ["EDITH-SIM-tm-3", "EDITH-SIM-scout"]
    with pytest.raises(ValueError, match="collide"):
        TeammateSim({"teammates": [{"callsign": "VIKING 1-3", "path": [{"t": 0, "e": 0, "n": 0}]},
                                   {"callsign": "SCOUT", "path": [{"t": 0, "e": 0, "n": 0}]}]},
                    _Clock())


def test_teammate_pli_matches_the_mover_and_paths_must_be_sorted():
    """STK-20: the PLI position is the scenario mover's (what simd draws); unsorted paths are
    rejected by the scenario model instead of being drawn somewhere else."""
    from edith_sim.mover import interp_path
    from edith_sim.scenario.model import Person

    p = Person.model_validate(SCN["teammates"][0])
    sim = TeammateSim(SCN, _Clock(), t0_ms=1_795_000_000_000)
    for t in (0, 33.3, 180, 400):
        ev = sim.events(1_795_000_000_000 + int(t * 1000))[0]
        e, n, _ = lla_to_enu(ev.lat, ev.lon, 210.0, SCENARIO_ORIGIN)
        me, mn, mh = interp_path(p.path, t)
        assert (e, n) == (pytest.approx(me, abs=0.01), pytest.approx(mn, abs=0.01))
        assert ev.course == pytest.approx(mh)
    with pytest.raises(ValueError, match="time order"):
        Person.model_validate({"callsign": "X", "path": [{"t": 9, "e": 0, "n": 0},
                                                         {"t": 1, "e": 1, "n": 1}]})


def test_path_heading_never_360():
    """STK-16."""
    from edith_sim.mover import interp_path
    from edith_sim.scenario.model import PathPt

    path = [PathPt(t=0, e=0, n=0), PathPt(t=1, e=-1e-18, n=1)]
    assert interp_path(path, 0.5)[2] == 0.0
    assert TeammateSim({"teammates": [{"callsign": "VIKING 1-2", "path": [
        {"t": 0, "e": 0, "n": 0}, {"t": 10, "e": -1e-18, "n": 1}]}]}, _Clock(),
        t0_ms=1_795_000_000_000).events(1_795_000_005_000)[0].course == 0.0
