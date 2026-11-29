"""Gateway HTTP: `/ui/touch` (companion touch confirm) and the presenter panel endpoints
(`/ui/say`, `/ui/stop`, `/ui/hud`: `EDITH_LOCAL_SAY=1`, loopback peers, token)."""

from __future__ import annotations

import asyncio
import time
from unittest import mock

import aiohttp
from aiohttp.test_utils import make_mocked_request
from edith_common.clock import ScaledClock
from edith_companion.bus import Bus
from edith_companion.config import CompanionConfig
from edith_companion.gateway import Gateway
from edith_companion.world import World


def _rig(tmp_path):
    cfg = CompanionConfig(ws_port=0, http_port=0, run_dir=tmp_path, hud="minimal")
    bus = Bus()
    got: list = []
    bus.subscribe("ui.*", lambda t, m: got.append((t, m)))
    return cfg, bus, Gateway(cfg, bus, World(bus=bus), ScaledClock(time.time_ns(), 1.0)), got


def test_ui_touch_and_panel(tmp_path, monkeypatch):
    cfg, bus, gw, got = _rig(tmp_path)

    async def go():
        await gw.start()
        base = f"http://127.0.0.1:{gw.http_port}"
        out = {}
        try:
            async with aiohttp.ClientSession() as s:
                async def post(path, body):
                    async with s.post(base + path, json=body) as r:
                        return r.status, await r.json()
                out["touch"] = await post("/ui/touch", {"token": cfg.token, "proposal_id": "p1",
                                                        "hold_ms": 1200})
                out["touch_bad"] = await post("/ui/touch", {"token": "x", "proposal_id": "p1",
                                                            "hold_ms": 1200})
                out["say_off"] = await post("/ui/say", {"token": cfg.token, "text": "confirm"})
                monkeypatch.setenv("EDITH_LOCAL_SAY", "1")
                out["say_badtok"] = await post("/ui/say", {"token": "x", "text": "confirm"})
                out["say"] = await post("/ui/say", {"token": cfg.token, "text": "confirm"})
                out["stop"] = await post("/ui/stop", {"token": cfg.token})
                async with s.get(f"{base}/ui/hud?token={cfg.token}") as r:
                    out["hud"] = (r.status, await r.json())
        finally:
            await gw.stop()
        return out

    o = asyncio.run(go())
    assert o["touch"][0] == 200 and o["touch_bad"][0] == 401
    assert o["say_off"][0] == 404 and o["say_badtok"][0] == 401
    assert o["say"][0] == 200 and o["stop"][0] == 200 and o["hud"][0] == 200
    assert "assets" in o["hud"][1]
    kinds = [t for t, _ in got]
    assert kinds == ["ui.touch", "ui.say", "ui.stop"]
    t = got[0][1]
    assert t["proposal_id"] == "p1" and t["up_ms"] - t["down_ms"] == 1200
    assert got[1][1]["text"] == "confirm"


def test_panel_refuses_non_loopback(tmp_path, monkeypatch):
    monkeypatch.setenv("EDITH_LOCAL_SAY", "1")
    cfg, _bus, gw, _ = _rig(tmp_path)
    tr = mock.Mock()
    tr.get_extra_info.side_effect = lambda k, d=None: ("192.168.1.30", 5555) if k == "peername" \
        else d
    req = make_mocked_request("POST", "/ui/say", transport=tr)
    assert gw._local_panel(req, cfg.token).status == 403
    tr.get_extra_info.side_effect = lambda k, d=None: ("127.0.0.1", 5555) if k == "peername" \
        else d
    assert gw._local_panel(make_mocked_request("POST", "/ui/say", transport=tr), cfg.token) is None
