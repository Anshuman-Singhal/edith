"""configure(): fence + GF_* push with read-back; mismatch → abort (PLAN D3a, C90)."""

from __future__ import annotations

import asyncio

import pytest
from edith_companion.assets import ConfigureAborted

from .contract.rig import ll, rig

FENCE = [ll(-300, -300), ll(300, -300), ll(300, 300), ll(-300, 300)]
GF = {"GF_ACTION": 1, "GF_MAX_VER_DIST": 120}


async def _ok():
    async with rig(4, "drone5") as ad:
        await ad.configure(FENCE, GF)
        assert ad.configured and len(ad.rig["vehicle"].fence) == 4
        with pytest.raises(ValueError):
            await ad.configure(None, {"COM_DL_LOSS_T": 8})  # only GF_* (C90)


async def _fence_mismatch():
    async with rig(5, "drone6") as ad:
        veh = ad.rig["vehicle"]
        orig = veh._commit

        def corrupt(mt, items):  # the vehicle stores a different polygon
            import dataclasses
            orig(mt, [dataclasses.replace(i, x=i.x + 1000) for i in items] if mt == 1 else items)

        veh._commit = corrupt
        with pytest.raises(ConfigureAborted, match="fence read-back mismatch"):
            await ad.configure(FENCE, GF)
        assert not ad.configured


async def _param_mismatch():
    async with rig(6, "drone7") as ad:
        veh = ad.rig["vehicle"]
        orig = veh._on_param_set

        def clamp(msg):
            orig(msg)
            veh.params["GF_MAX_VER_DIST"] = 100.0  # vehicle silently clamps

        veh._on_param_set = clamp
        with pytest.raises(ConfigureAborted, match="GF_MAX_VER_DIST"):
            await ad.configure(FENCE, GF)
        assert not ad.configured


async def _armed_refused():
    async with rig(7, "drone8") as ad:
        ad.dispatch("a1", ad.clock.now_ms() + 1)
        await ad.arm("a1")
        await ad.until(lambda: ad.armed, 3)
        with pytest.raises(ConfigureAborted, match="disarmed"):
            await ad.configure(FENCE, GF)
        ad.armed = False  # even if the adapter were fooled, the gate blocks on its own state
        ad.gate.armed = True
        with pytest.raises(ConfigureAborted):
            await ad.configure(FENCE, GF)


@pytest.mark.parametrize("case", [_ok, _fence_mismatch, _param_mismatch, _armed_refused])
def test_configure(case):
    asyncio.run(asyncio.wait_for(case(), 20))
