"""Gateway acceptance (PLAN D3a): hello + snapshot <500 ms, hud.state 2 Hz heartbeat ±10%,
text-injection refusal of glasses/emulator hellos, voice.text only in a PTT window, FakeGlasses
`say` order, card_shown emission, ping/pong, HTTP."""

from __future__ import annotations

import asyncio
import json
import time

import aiohttp
import pytest
from edith_common.clock import ScaledClock
from edith_companion.bus import Bus
from edith_companion.config import CompanionConfig
from edith_companion.gateway import CLOSE_AUTH, CLOSE_REFUSED_ROLE, Gateway
from edith_companion.world import World
from edith_tools.fake_glasses import FakeGlasses


class Rig:
    def __init__(self, tmp_path, **kw):
        self.cfg = CompanionConfig(ws_port=0, http_port=0, run_dir=tmp_path, **kw)
        self.bus = Bus()
        self.world = World(bus=self.bus)
        self.got: list[tuple[str, dict]] = []
        self.bus.subscribe("glasses.*", lambda t, m: self.got.append((t, m)))
        self.bus.subscribe("voice.final", lambda t, m: self.got.append((t, m)))
        self.bus.subscribe("gateway.*", lambda t, m: self.got.append((t, m)))
        self.gw = Gateway(self.cfg, self.bus, self.world, ScaledClock(time.time_ns(), 1.0))

    async def __aenter__(self):
        await self.gw.start()
        return self

    async def __aexit__(self, *exc):
        await self.gw.stop()

    def glasses(self, **kw) -> FakeGlasses:
        return FakeGlasses(self.gw.ws_url, self.cfg.token, **kw)


def run(coro, t=15):
    asyncio.run(asyncio.wait_for(coro, t))


def test_hello_and_snapshot_under_500ms(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            fg = r.glasses()
            await fg.connect()
            assert fg.hello.role == "companion" and fg.hello.proto == [1]
            assert fg.t_snapshot - fg.t_connect < 0.5
            assert fg.received[0].type == "sys.hello" and fg.received[1].type == "hud.state"
            await fg.close()
    run(go())


@pytest.mark.integration  # wall-clock rate windows: not for the shared-CPU unit tier (REPO-11)
def test_hud_heartbeat_2hz(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            fg = r.glasses()
            await fg.connect()
            await asyncio.sleep(0.6)
            n0, t0 = len(fg.states), time.monotonic()
            await asyncio.sleep(4.0)
            rate = (len(fg.states) - n0) / (time.monotonic() - t0)
            assert 1.8 <= rate <= 2.2, rate
            # on change: ≤10 Hz even when the world changes far faster
            n1, t1 = len(fg.states), time.monotonic()
            for i in range(100):
                r.world.set_operator_heading(float(i * 3))
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.2)
            rate = (len(fg.states) - n1) / (time.monotonic() - t1)
            assert 5 <= rate <= 10.5, rate
            await fg.close()
    run(go())


@pytest.mark.parametrize("role", ["glasses", "emulator"])
def test_text_injection_refuses_glasses_hello(tmp_path, role):
    async def go():
        async with Rig(tmp_path, allow_text_injection=True) as r:
            fg = r.glasses(role=role)
            with pytest.raises(ConnectionRefusedError):
                await fg.connect()
            assert fg.close_code == CLOSE_REFUSED_ROLE
            await fg.close()
            ok = r.glasses(role="fake")
            await ok.connect()  # the headless runner's role still connects
            await ok.close()
    run(go())


def test_glasses_hello_allowed_without_injection_and_bad_token(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            fg = r.glasses(role="glasses")
            await fg.connect()
            await fg.close()
            bad = FakeGlasses(r.gw.ws_url, "wrong")
            with pytest.raises(ConnectionRefusedError):
                await bad.connect()
            assert bad.close_code == CLOSE_AUTH
            await bad.close()
    run(go())


def test_say_order_and_ptt_window(tmp_path):
    async def go():
        async with Rig(tmp_path, allow_text_injection=True) as r:
            fg = r.glasses()
            await fg.connect()
            sid = fg.say("drone one scout nai one")
            await fg.flush()
            await asyncio.sleep(0.1)
            want = ["input.ptt_down", "voice.session.start", "voice.text", "input.ptt_up"]
            assert [k for k in fg.sent_kinds() if k not in ("sys.pong",)][1:] == want
            got = [(t, m) for t, m in r.got if t.startswith("glasses.")]
            kinds = [m["body"].kind if t == "glasses.input.event" else t for t, m in got]
            assert kinds == ["ptt_down", "glasses.voice.session.start", "glasses.voice.text",
                             "ptt_up"], kinds
            down = got[0][1]["body"]
            assert down.held_ms == 300 and down.ctx is not None
            assert got[1][1]["body"].trigger == "text" and got[1][1]["body"].session_id == sid
            finals = [m for t, m in r.got if t == "voice.final"]
            assert len(finals) == 1 and finals[0]["text"] == "drone one scout nai one"
            assert finals[0]["engine"] == "text"
            # voice.text outside a PTT window is ignored
            fg.enqueue("voice.text", {"session_id": sid, "text": "confirm"})
            await fg.flush()
            await asyncio.sleep(0.1)
            assert len([m for t, m in r.got if t == "voice.final"]) == 1
            assert any(t == "gateway.voice_text_ignored" for t, _ in r.got)
            await fg.close()
    run(go())


def test_voice_text_ignored_without_injection(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            fg = r.glasses()
            await fg.connect()
            fg.say("confirm")
            await fg.flush()
            await asyncio.sleep(0.1)
            assert not [m for t, m in r.got if t == "voice.final"]
            await fg.close()
    run(go())


def _proposal(pid):
    return {"proposal_id": pid, "rows": ["D1 LAUNCH + SEARCH", "NAI 1"], "expires_in_ms": 9000,
            "lockout_in_ms": 600, "confirm_with": ["voice"], "state": "lockout"}


def _alert(aid):
    return {"alert_id": aid, "tier": "caution", "label": "PERSON", "bearing_deg": 10.0,
            "range_m": 300.0, "ce_m": 20.0, "row2": "NEW", "row3": "", "gesture_dismiss": True,
            "shown_since_ms": 1, "flash_until_ms": 1,
            "queue": {"count": 0, "warning": 0, "caution": 0, "advisory": 0}}


def test_card_and_alert_events(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            fg = r.glasses()
            cards, alerts = [], []
            fg.on_card_shown(cards.append)
            fg.on_alert_shown(alerts.append)
            await fg.connect()
            r.world.set(hud_alert=_alert("a1"))
            await fg.wait_state(lambda s: s.alert is not None)
            r.world.set(hud_proposal=_proposal("p1"))
            await fg.wait_state(lambda s: s.proposal is not None)
            st = fg.last
            assert fg.ctx() == {"proposal_id": "p1", "alert_id": "a1"} and st.proposal
            r.world.set(hud_proposal=None)
            await fg.wait_state(lambda s: s.proposal is None and s.alert is not None)
            await fg.flush()
            await asyncio.sleep(0.1)
            assert cards == ["p1"] and alerts == ["a1", "a1"]
            assert fg.events == [("alert_shown", "a1"), ("alert_cleared", "a1"),
                                 ("card_shown", "p1"), ("card_cleared", "p1"),
                                 ("alert_shown", "a1")]
            ev = [m["body"] for t, m in r.got if t == "glasses.hud.event"]
            assert [(e.kind, e.ref) for e in ev] == fg.events
            # card_shown is re-emitted after reconnect while visible (C105)
            r.world.set(hud_proposal=_proposal("p2"))
            await fg.wait_state(lambda s: s.proposal is not None)
            await fg.close()
            fg2 = r.glasses()
            await fg2.connect()
            await fg2.flush()
            assert ("card_shown", "p2") in fg2.events
            await fg2.close()
    run(go())


def test_ping_pong_http_and_session_close(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            fg = r.glasses()
            await fg.connect()
            await asyncio.sleep(1.3)  # companion pings at 1 Hz; FakeGlasses answers
            s = next(iter(r.gw.sessions.values()))
            assert s.rtt_ms is not None and s.rtt_ms < 200
            fg.enqueue("sys.ping", {"t0_ms": 5})
            await fg.flush()
            await asyncio.sleep(0.1)
            pong = [e for e in fg.received if e.type == "sys.pong"]
            assert pong and pong[0].body.t0_ms == 5
            async with aiohttp.ClientSession() as http:
                base = f"http://127.0.0.1:{r.gw.http_port}"
                async with http.get(base + "/healthz") as resp:
                    h = json.loads(await resp.text())
                    assert h["ok"] and h["sessions"][0]["role"] == "fake"
                async with http.get(base + "/metrics") as resp:
                    assert "edith_gateway_hud_sent" in await resp.text()
            closed = []
            r.bus.subscribe("session.closed", lambda t, m: closed.append(m))
            await fg.close()
            await asyncio.sleep(0.1)
            assert closed and closed[0]["role"] == "fake"  # I4 hook
    run(go())
