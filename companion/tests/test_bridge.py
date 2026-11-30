"""World ↔ WS-H bridge: real HudProjector/AlertEngine projection and link_lost alerts."""

from __future__ import annotations

import time

from edith_common.clock import ScaledClock
from edith_common.models import AssetState
from edith_companion.bus import Bus
from edith_companion.eventlog import EventLog, read_events
from edith_companion.world import World
from edith_companion.world.bridge import HudBridge, LinkAlerts


def _asset() -> AssetState:
    return AssetState.model_validate({
        "asset_id": "drone2", "callsign": "DRONE 2", "chip": "D2", "kind": "quad",
        "link": {"state": "lost", "last_heard_ms": 1_795_000_000_000},
        "pos": {"lat": 40.071, "lon": -88.63, "alt_msl_m": 270, "alt_agl_m": 60},
        "att": {"roll_deg": 0, "pitch_deg": 0, "yaw_deg": 90},
        "vel_ned": {"n_mps": 0, "e_mps": 0, "d_mps": 0}, "battery_pct": 90,
        "mode": "AUTO.LOITER", "armed": True, "landed": False,
        "failsafe": {"dll_action": "return", "dll_countdown_s": 4.0}, "task": {},
        "sensors": []})


def test_link_lost_alert_projected_and_logged(tmp_path):
    clock = ScaledClock(time.time_ns(), 1.0)
    bus, log = Bus(), EventLog(tmp_path, clock)
    log.attach(bus)
    world = World(bus=bus)
    world.set_asset(_asset())
    br = HudBridge(bus)
    LinkAlerts(bus, br, world, clock)
    st = br.project(world, clock.now_ms(), 0)
    assert st.alert is None and st.assets[0].chip == "D2"
    bus.publish("asset.link", {"asset_id": "drone2", "state": "lost", "prev": "degraded"})
    st = br.project(world, clock.now_ms(), 1)
    assert st.alert is not None and st.alert.label == "D2 LINK" and st.alert.tier == "caution"
    bus.publish("asset.link", {"asset_id": "drone2", "state": "ok", "prev": "lost"})
    st = br.project(world, clock.now_ms() + 100, 2)
    assert st.alert is None
    log.close()
    rec = read_events(tmp_path, ["alert.created"])
    assert len(rec) == 1 and rec[0]["kind"] == "alert.created" and "alert_id" in rec[0]


class _Safety:
    """The safety FSM's card block (D3b owns its timing); the bridge adds queue and eta_s."""

    def __init__(self) -> None:
        self.block = None

    def hud_proposal(self):
        return dict(self.block) if self.block else None


def test_bridge_card_carries_queue_and_eta(tmp_path):
    """BACKLOG #8/#9: the live card (SafetyCore's block) gets the +N queue and the SENT ETA."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).parent / "hud"))
    from _h_scenes import T0, asset, proposal

    bus = Bus()
    clock = ScaledClock(time.time_ns(), 1.0)
    world = World(bus=bus)
    world.set_asset(asset(1, 0, -1000))
    world.set_asset(_asset())
    br = HudBridge(bus)
    br.safety = _Safety()
    br.safety.block = {"proposal_id": "p-0001", "rows": ["DRONE 1 → SEARCH NAI 1", "x"],
                       "expires_in_ms": 9000, "lockout_in_ms": 0,
                       "confirm_with": ["voice"], "state": "await_confirm"}
    world.proposal = proposal()
    br.engine.set_card_open(True, T0)
    LinkAlerts(bus, br, world, clock)
    bus.publish("asset.link", {"asset_id": "drone2", "state": "lost", "prev": "degraded"})
    st = br.project(world, T0, 0)
    assert st.alert is None and st.proposal.queue.model_dump() == {
        "count": 1, "warning": 0, "caution": 1, "advisory": 0}
    assert st.proposal.eta_s is None                     # ETA only once SENT (BACKLOG #9)
    br.safety.block["state"] = "sent"                    # confirmed: the core says SENT (RUN-7)
    st = br.project(world, T0, 1)
    assert st.proposal.state == "sent" and st.proposal.eta_s == 125    # 1250 m at 10 m/s


def test_hud_view_fills_task_steps_from_the_proposal():
    """R2-3: AssetPorts reports `step_idx` and "<verb> <status>" only; the bridge knows each
    proposal's steps from `safety.proposal`, so the projector can tell the task is done."""
    from types import SimpleNamespace

    from edith_companion.hud.world_view import task_active
    from edith_companion.world.bridge import world_view

    bus = Bus()
    world, br = World(bus=bus), HudBridge(bus)
    bus.publish("safety.proposal", SimpleNamespace(
        proposal_id="p1", steps=[SimpleNamespace(verb="takeoff"), SimpleNamespace(verb="orbit")]))
    a = _asset()
    for status, idx, active in (("takeoff completed", 0, True), ("orbit completed", 1, False)):
        task = {"proposal_id": "p1", "step_idx": idx, "status": status}
        world.set_asset(a.model_copy(update={"task": a.task.model_copy(update=task)}))
        (got,) = world_view(world, 0, br.task_steps).assets
        assert got.task.steps == ["takeoff", "orbit"] and task_active(got.task) is active
        assert task_active(world.assets["drone2"].task) is False    # without steps: over
