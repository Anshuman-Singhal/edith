"""Contract-suite rig: real AssetAdapter over UDP ⇄ linkshaper Relay ⇄ MockVehicle (sim §2/§3).

`--assets px4` (env `EDITH_CONTRACT_ASSETS=px4`) is D15 and skips here until PX4 is approved.
"""

from __future__ import annotations

import os
import time
from contextlib import asynccontextmanager

import pytest
from edith_common.clock import ScaledClock
from edith_common.geo import SCENARIO_ORIGIN, enu_to_lla
from edith_common.ports import port, random_base
from edith_companion.assets import AssetAdapter
from edith_companion.config import AssetConfig

SPEED = 10.0
ASSETS = os.environ.get("EDITH_CONTRACT_ASSETS", "mock")


def ll(e: float, n: float) -> tuple[float, float]:
    lat, lon, _ = enu_to_lla(e, n, 0.0, SCENARIO_ORIGIN)
    return lat, lon


def _base() -> int:
    env = os.environ.get("EDITH_PORT_BASE")
    return int(env) if env else random_base()  # avoid parallel builders


@asynccontextmanager
async def rig(instance: int = 0, asset_id: str = "drone1"):
    if ASSETS != "mock":
        pytest.skip("contract --assets px4 needs PX4 SIH (D15, approval-gated L14)")
    mock = pytest.importorskip("edith_sim.mock.vehicle")
    from edith_sim.linkshaper.relay import Relay
    from edith_sim.linkshaper.shaper import Shaper
    from edith_sim.mock.udp import UdpMock
    from edith_sim.profile import load_profile

    profile = load_profile()
    base = _base()
    clock = ScaledClock(time.time_ns(), SPEED)
    veh = mock.MockVehicle(profile, instance, SCENARIO_ORIGIN, (0.0, 0.0), seed=1)
    um = UdpMock(veh, clock, port("vehicle", instance, base),
                 port("shaper_from_vehicle", instance, base))
    shaper = Shaper()
    relay = Relay(shaper, clock, {asset_id: instance}, tak=False, base=base)
    ad = AssetAdapter(AssetConfig(asset_id=asset_id, instance=instance,
                                  mav_port=port("companion_mavlink", instance, base)),
                      clock=clock, dl_loss_t=profile["COM_DL_LOSS_T"],
                      fail_act_t=profile["COM_FAIL_ACT_T"], nav_dll_act=int(profile["NAV_DLL_ACT"]))
    relay.start()
    um.start()
    try:
        await ad.connect(timeout_s=5.0)
        await ad.until(lambda: ad.landed is not None, 5.0)
        ad.rig = {"vehicle": veh, "shaper": shaper, "relay": relay, "clock": clock,
                  "profile": profile, "asset_id": asset_id}
        yield ad
    finally:
        await ad.close()
        um.stop()
        relay.stop()


class StandInAuthority:
    """Stand-in for the safety core's `authorize_motion` (the one MOTION authority): a proposal
    is authorised until the next hold on the asset (I7 lives in the core; this mirrors it)."""

    def __init__(self, ad: AssetAdapter) -> None:
        self.ok: set[str] = set()
        hold = ad.hold

        async def holding(*a, **kw):
            self.ok.clear()                     # a stop kills every earlier authority
            return await hold(*a, **kw)

        ad.hold = holding
        ad.gate.authorizer = lambda _aid, pid: pid in self.ok


def authorise(ad: AssetAdapter, pid: str) -> None:
    """The safety core hands over a confirmed, dispatched proposal."""
    auth = getattr(ad, "stand_in", None) or StandInAuthority(ad)
    ad.stand_in = auth
    auth.ok.add(pid)


def jam(ad: AssetAdapter, duration_s: float) -> None:
    from edith_sim.linkshaper.shaper import jam_windows

    r = ad.rig
    r["shaper"].add(*jam_windows(r["relay"].sim_s(), duration_s, [f"mavlink:{r['asset_id']}"]))
