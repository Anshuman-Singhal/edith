"""Gateway HTTP `/ui/*` (L30): loopback peers, `Authorization: Bearer`, JSON bodies only;
companion touch confirm stamped on the companion clock (`/ui/touch/down` → `/ui/touch/up`,
SAF-10); HOLD ALL always available (SAF-11); the presenter panel `/ui/say` behind
`EDITH_LOCAL_SAY=1`."""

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
    bus.subscribe("ui.*", lambda t, m: got.append((t, dict(m))))
    return cfg, bus, Gateway(cfg, bus, World(bus=bus), ScaledClock(time.time_ns(), 1.0)), got


def _run(gw, fn):
    async def go():
        await gw.start()
        try:
            async with aiohttp.ClientSession() as s:
                return await fn(s, f"http://127.0.0.1:{gw.http_port}")
        finally:
            await gw.stop()

    return asyncio.run(asyncio.wait_for(go(), 20))


def test_ui_auth_json_and_touch(tmp_path, monkeypatch):
    monkeypatch.delenv("EDITH_LOCAL_SAY", raising=False)
    cfg, bus, gw, got = _rig(tmp_path)
    auth = {"Authorization": f"Bearer {cfg.token}"}

    async def fn(s, base):
        out = {}

        async def post(path, body=None, headers=auth, **kw):
            async with s.post(base + path, json=body if body is not None else {},
                              headers=headers, **kw) as r:
                return r.status, await r.json(content_type=None)

        out["no_auth"] = await post("/ui/stop", headers={})
        out["body_token"] = await post("/ui/stop", {"token": cfg.token}, headers={})
        out["bad_auth"] = await post("/ui/stop", headers={"Authorization": "Bearer x"})
        async with s.post(base + "/ui/touch/down", data='{"proposal_id": "p1"}',
                          headers={**auth, "Content-Type": "text/plain"}) as r:
            out["text_plain"] = r.status
        out["lone_up"] = await post("/ui/touch/up", {"proposal_id": "p1"})
        out["down"] = await post("/ui/touch/down", {"proposal_id": "p1"})
        await asyncio.sleep(0.3)
        out["up_other"] = await post("/ui/touch/up", {"proposal_id": "p2"})
        out["down2"] = await post("/ui/touch/down", {"proposal_id": "p1"})
        await asyncio.sleep(0.3)
        out["up"] = await post("/ui/touch/up", {"proposal_id": "p1"})
        out["stop"] = await post("/ui/stop")             # SAF-11: no EDITH_LOCAL_SAY needed
        out["say_off"] = await post("/ui/say", {"text": "drone one rtl"})
        async with s.get(base + "/ui/hud", headers=auth) as r:
            out["hud"] = (r.status, await r.json())
        async with s.get(base + "/ui/hud") as r:
            out["hud_noauth"] = r.status
        return out

    o = _run(gw, fn)
    assert o["no_auth"][0] == 401 and o["body_token"][0] == 401 and o["bad_auth"][0] == 401
    assert o["text_plain"] == 415
    assert o["lone_up"][0] == 409 and o["lone_up"][1]["ok"] is False
    assert o["up_other"][0] == 409
    assert o["down"][0] == 200 and o["up"][0] == 200
    assert o["up"][1]["ok"] is False                  # no safety core subscribed: no verdict
    assert 250 <= o["up"][1]["held_ms"] <= 1000
    assert o["stop"][0] == 500 and o["stop"][1]["ok"] is False   # no core: no stop issued
    assert o["say_off"][0] == 404
    assert o["hud"][0] == 200 and "assets" in o["hud"][1] and o["hud_noauth"] == 401
    kinds = [t for t, _ in got]
    assert kinds == ["ui.touch", "ui.touch.result", "ui.stop", "ui.stop.result"]
    t, res = got[0][1], got[1][1]
    assert t["proposal_id"] == "p1" and 250 <= t["up_ms"] - t["down_ms"] <= 1000
    assert "result" not in t                              # R2-5: no placeholder verdict
    assert res["result"] is None and res["reason"] == "no safety core"


def test_ui_results_are_published_after_the_verdict(tmp_path, monkeypatch):
    """R2-5: the `.result` record carries the handler's verdict; a handler that reports a
    core error makes `/ui/say` fail, never `ok: true`."""
    monkeypatch.setenv("EDITH_LOCAL_SAY", "1")
    cfg, bus, gw, got = _rig(tmp_path)
    bus.subscribe("ui.stop", lambda t, m: m.update(result={"stop_id": "x"}))
    bus.subscribe("ui.say", lambda t, m: m.update(error="core_error"))
    auth = {"Authorization": f"Bearer {cfg.token}"}

    async def fn(s, base):
        out = {}
        for path, body in (("/ui/stop", {}), ("/ui/say", {"text": "drone one rtl"})):
            async with s.post(base + path, json=body, headers=auth) as r:
                out[path] = (r.status, await r.json())
        return out

    o = _run(gw, fn)
    assert o["/ui/stop"] == (200, {"ok": True, "stop": {"stop_id": "x"}})
    assert o["/ui/say"][0] == 500 and o["/ui/say"][1]["ok"] is False
    res = dict(got)
    assert res["ui.stop.result"]["result"] == {"stop_id": "x"}
    assert res["ui.say.result"]["error"] == "core_error"


def test_ui_say_panel(tmp_path, monkeypatch):
    monkeypatch.setenv("EDITH_LOCAL_SAY", "1")
    cfg, bus, gw, got = _rig(tmp_path)
    bus.subscribe("ui.say", lambda t, m: m.update(result="vs-panel-1"))

    async def fn(s, base):
        async with s.post(base + "/ui/say", json={"text": "drone one rtl"},
                          headers={"Authorization": f"Bearer {cfg.token}"}) as r:
            return r.status, await r.json()

    status, body = _run(gw, fn)
    assert status == 200 and body == {"ok": True, "text": "drone one rtl",
                                      "result": "vs-panel-1"}


def test_ui_refuses_non_loopback(tmp_path):
    cfg, _bus, gw, _ = _rig(tmp_path)
    tr = mock.Mock()
    tr.get_extra_info.side_effect = lambda k, d=None: ("192.168.1.30", 5555) if k == "peername" \
        else d
    req = make_mocked_request("POST", "/ui/touch/up", transport=tr,
                              headers={"Authorization": f"Bearer {cfg.token}",
                                       "Content-Type": "application/json"})
    _b, no = asyncio.run(gw._ui(req))
    assert no is not None and no.status == 403


def test_ui_say_typed_confirm_is_409(tmp_path, monkeypatch):
    monkeypatch.setenv("EDITH_LOCAL_SAY", "1")
    cfg, bus, gw, got = _rig(tmp_path)
    bus.subscribe("ui.say", lambda t, m: m.update(error="typed_confirm_refused", hint="h"))

    async def fn(s, base):
        async with s.post(base + "/ui/say", json={"text": "confirm"},
                          headers={"Authorization": f"Bearer {cfg.token}"}) as r:
            return r.status, await r.json()

    status, body = _run(gw, fn)
    assert status == 409 and body["error"] == "typed_confirm_refused" and body["ok"] is False
