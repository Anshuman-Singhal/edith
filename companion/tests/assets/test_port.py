"""`AssetPorts` (the core's non-blocking AssetPort facade): review SAF-6, SAF-14, SAF-15, SAF-16."""

from __future__ import annotations

import asyncio
import time

from edith_common.clock import ScaledClock
from edith_common.geo import SCENARIO_ORIGIN
from edith_companion.assets.adapter import CommandFailed
from edith_companion.assets.outbound import OutboundGate
from edith_companion.assets.port import AssetPorts


class StubAdapter:
    """Just what AssetPorts touches; commands are scripted per test."""

    def __init__(self):
        self.clock = ScaledClock(time.time_ns(), 1.0)
        self.bus = None
        self.task_info: dict = {}
        self.gate = OutboundGate("drone1")
        self.mode = 0
        self.origin = SCENARIO_ORIGIN
        self.lat = self.lon = 0.0
        self.hold_delay = 0.0
        self.holds = 0

    def cancel_tasks(self):
        return []

    async def until(self, cond, timeout_sim_s, poll_sim_s=0.1):
        return bool(cond())

    async def hold(self, stop_id=None):
        self.holds += 1
        await asyncio.sleep(self.hold_delay)
        return 0                                    # ACKed (MAV_RESULT_ACCEPTED)

    async def goto(self, lat, lon, alt, pid):
        raise ValueError("bad reposition args")      # not a CommandFailed

    async def rtl(self, pid):
        return 0


def _ports():
    ad = StubAdapter()
    got = []
    return ad, AssetPorts({"drone1": ad}, on_execution=got.append), got


def test_any_job_error_reports_failed_and_the_chain_lives_on():
    async def go():
        ad, ports, got = _ports()
        ports.goto("drone1", 40.0, -75.0, 60.0, proposal_id="p1", step_idx=0)
        ports.rtl("drone1", proposal_id="p2", step_idx=0)
        await asyncio.sleep(0.3)
        return got

    got = asyncio.run(go())
    assert [(e.proposal_id, e.verb, e.status) for e in got][:2] == [
        ("p1", "goto", "failed"), ("p2", "rtl", "accepted")]
    assert "ValueError" in got[0].detail


def test_cancel_tasks_cancels_an_in_flight_hold():
    async def go():
        ad, ports, got = _ports()
        ad.hold_delay = 5.0                          # a retrying hold on a lossy link
        ports.hold("drone1", stop_id="st-1")
        await asyncio.sleep(0.05)
        out = ports.cancel_tasks("drone1")            # a newer confirmed command dispatches
        await asyncio.sleep(0.05)
        return out, got

    out, got = asyncio.run(go())
    assert "drone1.hold" in out
    assert [e.status for e in got] == []             # no late LOITER report


def test_hold_acked_but_not_loitering_is_failed():
    async def go():
        ad, ports, got = _ports()
        ports.hold("drone1", stop_id="st-2")
        await asyncio.sleep(0.1)
        return got

    got = asyncio.run(go())
    assert [(e.verb, e.status) for e in got] == [("hold", "accepted"), ("hold", "failed")]


def test_search_without_an_area_fails_instead_of_inventing_one():
    async def go():
        ad, ports, got = _ports()
        return ports.upload_mission("drone1", [(40.0, -75.0)], 60.0, takeoff=False,
                                    proposal_id="p3", step_idx=0)

    e = asyncio.run(go())
    assert e.status == "failed" and e.detail == "no search area"


def test_command_failed_is_still_rejected_or_failed():
    async def go():
        ad, ports, got = _ports()

        async def rtl(pid):
            raise CommandFailed("command 20 rejected: MAV_RESULT 4")

        ad.rtl = rtl
        ports.rtl("drone1", proposal_id="p4", step_idx=0)
        await asyncio.sleep(0.1)
        return got

    assert [e.status for e in asyncio.run(go())] == ["rejected"]
