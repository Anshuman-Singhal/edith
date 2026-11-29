"""Adapter contract suite vs MockVehicle at 10× (PLAN D3a, sim §2 "Contract suite", C89)."""

from __future__ import annotations

import asyncio
import time

import pytest
from edith_common.px4 import modes as M

from .rig import authorise, jam, ll, rig

pytestmark = pytest.mark.contract

ALT = 30.0


def _run(coro, budget_wall_s: float):
    t0 = time.monotonic()
    asyncio.run(asyncio.wait_for(coro, budget_wall_s))
    return time.monotonic() - t0


def statuses(execs):
    return [(e.verb, e.status) for e in execs]


async def _sequence():
    async with rig(0) as ad:
        modes_seen = []
        ad.bus = type("B", (), {"publish": lambda s, t, m: modes_seen.append(m["mode"])
                                if t == "asset.mode" else None})()
        authorise(ad, "p1")
        ex = await ad.execute("p1", [{"verb": "takeoff", "params": {"alt_agl_m": ALT}}])
        assert ("arm", "completed") in statuses(ex) and ex[-1].status == "completed"
        assert ad.armed and ad.in_air() and abs(ad.alt_rel - ALT) <= 1.5

        lat, lon = ll(0, 80)
        authorise(ad, "p2")
        ex = await ad.execute("p2", [{"verb": "goto",
                                      "params": {"lat": lat, "lon": lon, "alt_agl_m": ALT}}])
        assert ex[-1].status == "completed" and ad.mode == M.AUTO_LOITER

        authorise(ad, "p3")
        ex = await ad.execute("p3", [{"verb": "orbit", "params": {
            "lat": lat, "lon": lon, "radius_m": 40, "alt_agl_m": ALT}}])
        assert ex[-1].status == "in_progress" and ad.mode_name == "POSCTL.ORBIT"
        await ad.clock.asleep(5)

        poly = [ll(-40, 120), ll(40, 120), ll(40, 180), ll(-40, 180)]
        authorise(ad, "p4")
        task = ad.start("p4", [{"verb": "search", "params": {"polygon": poly,
                                                             "alt_agl_m": ALT}}])
        assert await ad.until(lambda: ad.mode_name == "AUTO.MISSION", 10)
        ex = await task
        assert ex[-1].status == "completed", statuses(ex)
        assert await ad.until(lambda: ad.mode == M.AUTO_LOITER, 3)  # mission end -> LOITER

        # a second search, interrupted by the safety stop: task aborted, then hold
        authorise(ad, "p5")
        task = ad.start("p5", [{"verb": "search", "params": {"polygon": poly,
                                                             "alt_agl_m": ALT}}])
        assert await ad.until(lambda: ad.mode_name == "AUTO.MISSION", 10)
        r = await ad.hold(stop_id="s1")
        assert r == 0
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await ad.until(lambda: ad.mode == M.AUTO_LOITER, 3)
        # I7: the pre-stop authority is dead
        assert not ad.gate.check(_dummy_rtl(ad), "p5").allowed

        authorise(ad, "p6")
        ex = await ad.execute("p6", [{"verb": "rtl", "params": {}}], wait_completed=False)
        assert ex[-1].status == "accepted"
        assert await ad.until(lambda: ad.mode_name == "AUTO.RTL", 3)
        authorise(ad, "p7")
        ex = await ad.execute("p7", [{"verb": "land", "params": {}}])
        assert ex[-1].status == "completed", statuses(ex)
        assert ad.landed and not ad.armed
        assert [b["command"] for b in ad.gate.blocked] == [20]  # only the I7 probe above
        for m in ("AUTO.TAKEOFF", "AUTO.LOITER", "POSCTL.ORBIT", "AUTO.MISSION", "AUTO.RTL",
                  "AUTO.LAND"):
            assert m in modes_seen, (m, modes_seen)


def _dummy_rtl(ad):
    from edith_common.px4 import encode as E

    return E.rtl(ad.mav, ad.tsys)


def test_full_sequence_vs_mock():
    assert _run(_sequence(), 40) < 40


async def _landed_search():
    async with rig(1, "drone2") as ad:
        poly = [ll(-40, 60), ll(40, 60), ll(40, 120), ll(-40, 120)]
        authorise(ad, "q1")
        task = ad.start("q1", [{"verb": "takeoff", "params": {"alt_agl_m": ALT}},
                               {"verb": "search", "params": {"polygon": poly,
                                                             "alt_agl_m": ALT}}])
        assert await ad.until(lambda: ad.mode_name == "AUTO.MISSION", 10)
        ex = await task
        st = statuses(ex)
        assert st[0] == ("arm", "sent") and ("search", "completed") in st, st
        assert ex[-1].step_idx == 1
        # the mission was uploaded before arm and carries NAV_TAKEOFF first (C09)
        kinds = [m.get_type() for _, _, m in ad.sent if m.get_type() != "HEARTBEAT"]
        assert kinds.index("MISSION_COUNT") < kinds.index("COMMAND_INT")
        assert ad.rig["vehicle"].mission[0].command == 22


def test_landed_search_vs_mock():
    assert _run(_landed_search(), 25) < 25


async def _landed_orbit():
    async with rig(2, "drone3") as ad:
        lat, lon = ll(60, 60)
        authorise(ad, "o1")
        ex = await ad.execute("o1", [{"verb": "orbit", "params": {
            "lat": lat, "lon": lon, "radius_m": 50, "alt_agl_m": ALT}}])
        st = statuses(ex)
        assert st[:2] == [("arm", "completed"), ("takeoff", "accepted")], st
        assert ("takeoff", "completed") in st and st[-1] == ("orbit", "in_progress")
        assert ad.alt_rel >= 0.9 * ALT - 0.5 and ad.mode_name == "POSCTL.ORBIT"


def test_landed_orbit_vs_mock():
    assert _run(_landed_orbit(), 15) < 15


async def _dll():
    async with rig(3, "drone4") as ad:
        p = ad.rig["profile"]
        loss, act = p["COM_DL_LOSS_T"], p["COM_FAIL_ACT_T"]
        authorise(ad, "d1")
        await ad.execute("d1", [{"verb": "takeoff", "params": {"alt_agl_m": ALT}}])
        jam(ad, loss + act + 4)
        t0 = ad.now_s()
        assert await ad.until(lambda: ad.link.state(ad.now_s()) == "degraded", 3, 0.05)
        assert 1.3 <= ad.now_s() - t0 <= 2.2
        assert await ad.until(lambda: ad.link.state(ad.now_s()) == "lost", loss + 2, 0.05)
        assert loss - 0.3 <= ad.now_s() - t0 <= loss + 0.6
        assert ad.telemetry().failsafe.dll_countdown_s is not None
        held = await ad.hold(stop_id="s-lost")
        assert held is None  # never sent / queued for a lost link
        # link back: the vehicle took the delayed RTL (LOITER for COM_FAIL_ACT_T first)
        assert await ad.until(lambda: ad.link.state(ad.now_s()) == "ok", act + 10, 0.05)
        assert await ad.until(lambda: ad.mode_name == "AUTO.RTL", 2)
        trace = [ev for ev in ad.rig["vehicle"].trace if ev["ev"] == "mode"]
        reasons = [e.get("reason") for e in trace]
        assert "dll_hold" in reasons and "dll_action" in reasons
        th = next(e["t"] for e in trace if e.get("reason") == "dll_hold")
        ta = next(e["t"] for e in trace if e.get("reason") == "dll_action")
        assert abs((ta - th) - act) < 0.1
        await ad.clock.asleep(1)
        assert ad.mode_name == "AUTO.RTL"  # persists after the link returns (C89)
        r = await ad.hold(stop_id="s2")
        assert r == 0
        assert await ad.until(lambda: ad.mode == M.AUTO_LOITER, 3)


def test_dll_case_vs_mock():
    assert _run(_dll(), 15) < 15
