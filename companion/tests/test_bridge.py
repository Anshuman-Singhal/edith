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
