"""`world/wiring.py` in process (review REPO-7): the real Companion assembly (Bus, World,
Gateway, AssetAdapter over UDP to a MockVehicle, SafetyWiring) at speed 5, driven by a
FakeGlasses with text injection. Covers the authorizer install, voice → proposal → confirm →
exactly one dispatch, the active-session rule (SAF-5), I4, the panel (L29), companion touch
(SAF-10), HOLD ALL (SAF-11), hold-failed alerts (SAF-6), home (SAF-13) and the supervised
ticker (RUN-1)."""

from __future__ import annotations

import asyncio
import json
import socket
import time
from pathlib import Path

import aiohttp
import pytest
import yaml
from edith_common.clock import ScaledClock
from edith_common.geo import SCENARIO_ORIGIN
from edith_companion.__main__ import Companion
from edith_companion.config import AssetConfig, CompanionConfig
from edith_tools.fake_glasses import FakeGlasses

SPEED = 5.0
ROOT = Path(__file__).resolve().parents[2]


def _free_udp() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


async def _until(pred, timeout=5.0, what=""):
    t0 = time.monotonic()
    while not pred():
        if time.monotonic() - t0 > timeout:
            raise TimeoutError(what)
        await asyncio.sleep(0.02)


class Rig:
    def __init__(self, tmp_path):
        from edith_sim.mock.udp import UdpMock
        from edith_sim.mock.vehicle import MockVehicle
        from edith_sim.profile import load_profile

        self.clock = ScaledClock(time.time_ns(), SPEED)
        mav = _free_udp()
        cfg = CompanionConfig(ws_port=0, http_port=0, run_dir=tmp_path, perception=False,
                              tak="off", hud="real", allow_text_injection=True,
                              assets=[AssetConfig(asset_id="drone1", instance=0, mav_port=mav)])
        sc = yaml.safe_load((ROOT / "scenarios/demo_vignette.yaml").read_text())
        self.comp = Companion(cfg, clock=self.clock, scenario=sc)
        veh = MockVehicle(load_profile(), 0, SCENARIO_ORIGIN, (0.0, 0.0), seed=1)
        self.mock = UdpMock(veh, self.clock, _free_udp(), mav)
        self.out: list[dict] = []
        self.comp.bus.subscribe("outbound.sent", lambda _t, r: self.out.append(r))
        self.core = self.comp.safety.core

    async def __aenter__(self):
        self.mock.start()
        await self.comp.start()
        return self

    async def __aexit__(self, *exc):
        await self.comp.stop()
        self.mock.stop()

    async def glasses(self) -> FakeGlasses:
        fg = FakeGlasses(self.comp.gateway.ws_url, self.comp.cfg.token, clock=self.clock)
        await fg.connect(3.0)
        return fg

    def motion(self, pid=None):
        return [r for r in self.out if r["cls"] == "MOTION"
                and (pid is None or r["proposal_id"] == pid)]

    async def card(self, fg, text) -> str:
        fg.say(text)
        await fg.flush()
        await _until(lambda: self.core.live is not None
                     and self.core.live.state == "await_confirm", 5, f"card for {text!r}")
        return self.core.live.id


def run(coro, t=40):
    asyncio.run(asyncio.wait_for(coro, t))


def test_wiring_voice_confirm_sessions_panel_touch_stop(tmp_path):
    pytest.importorskip("edith_sim.mock.vehicle")

    async def go():
        async with Rig(tmp_path) as r:
            ad = r.comp.adapters["drone1"]
            assert ad.gate.authorizer == r.core.authorize_motion       # sole MOTION authority
            rej = []
            r.comp.bus.subscribe("safety.confirm.rejected", lambda _t, m: rej.append(m))
            fg = await r.glasses()
            await _until(lambda: "drone1" in r.comp.world.assets and ad.home is not None, 10,
                         "drone1 telemetry + home")
            # voice command -> card; nothing moves before the confirm
            pid = await r.card(fg, "drone one scout nai one")
            await asyncio.sleep(0.2)
            assert r.motion() == []
            fg.say("confirm")
            await fg.flush()
            await _until(lambda: r.core.proposals[pid].state == "dispatched", 5, "dispatch")
            await _until(lambda: r.motion(pid), 5, "MOTION on the wire")
            assert {x["proposal_id"] for x in r.motion()} == {pid}
            ti = ad.task_info                                      # steps come with the dispatch
            assert ti["proposal_id"] == pid and ti["steps"][-1] == "search", ti
            # RUN-7: the glasses see the settled card: SENT, then ACK
            await fg.wait_state(lambda st: st.proposal is not None
                                and st.proposal.proposal_id == pid
                                and st.proposal.state == "acked", 5, include_existing=True)

            # L29: a typed panel confirm is refused
            await _until(lambda: not r.comp.world.assets["drone1"].landed, 15, "airborne")
            pid2 = await r.card(fg, "drone one orbit nai two")
            say = {"text": "confirm", "result": None, "error": None}
            r.comp.bus.publish("ui.say", say)
            assert say["result"] is None and say["error"] == "typed_confirm_refused"
            assert "confirm on the glasses" in say["hint"]
            assert r.core.proposals[pid2].state == "await_confirm"

            # SAF-10: companion touch, stamped on the companion clock, verdict returned
            base = f"http://127.0.0.1:{r.comp.gateway.http_port}"
            auth = {"Authorization": f"Bearer {r.comp.cfg.token}"}
            async with aiohttp.ClientSession() as http:
                async def post(path, body):
                    async with http.post(base + path, json=body, headers=auth) as resp:
                        return await resp.json()

                await post("/ui/touch/down", {"proposal_id": pid2})
                await asyncio.sleep(0.05)                          # 250 ms sim: too short
                short = await post("/ui/touch/up", {"proposal_id": pid2})
                await post("/ui/touch/down", {"proposal_id": pid2})
                await asyncio.sleep(0.3)                           # 1500 ms sim
                good = await post("/ui/touch/up", {"proposal_id": pid2})
                assert short["ok"] is False and good["ok"] is True, (short, good, rej)
                assert r.core.proposals[pid2].state == "dispatched"
                # SAF-11: HOLD ALL over HTTP, no panel flag
                stop = await post("/ui/stop", {})
                assert stop["ok"] and stop["stop"]["source"] == "companion"
            assert not r.core.authorize_motion("drone1", pid2)
            # R2-5: events.jsonl has the real verdicts, written after them
            rows = [{"kind": e["kind"], **e.get("body", e)}
                    for e in map(json.loads, (tmp_path / "events.jsonl").read_text().splitlines())]
            touch = [x for x in rows if x["kind"] == "ui.touch.result"]
            assert [(x["result"], x["reason"]) for x in touch] == [
                (False, "refused by the confirm rule"), (True, "confirmed")]
            assert [x["result"]["source"] for x in rows if x["kind"] == "ui.stop.result"] \
                == ["companion"]
            assert all("result" not in x for x in rows if x["kind"] == "ui.touch")

            # SAF-5 / I4: a reconnect becomes the active session; the stale one is ignored
            pid3 = await r.card(fg, "drone one orbit nai two")
            fg2 = await r.glasses()
            assert r.core.proposals[pid3].state == "invalidated"     # replaced session
            fg.say("drone one return to base")                       # stale session
            await fg.flush()
            await asyncio.sleep(0.2)
            assert r.core.live is None
            await fg.close()                                         # late close of s1
            await asyncio.sleep(0.2)
            assert r.core.connected
            pid4 = await r.card(fg2, "drone one orbit nai two")
            await fg2.close()                                        # I4
            await _until(lambda: r.core.proposals[pid4].state == "invalidated", 3, "I4")
            assert not r.core.connected
            assert not r.comp.safety.monitor.violations

            # SAF-6: a failed hold raises a WARNING alert
            r.comp.safety._emit("hold_failed", {"asset_id": "drone1", "stop_id": "st",
                                                "status": "failed", "detail": "no ACK"})
            assert any(a.tier == "warning" and a.label == "D1 TASK"
                       for a in r.comp.world.alerts.values())

            # RUN-1: one bad projection never kills the safety ticker
            orig = r.core.hud_proposal
            calls = {"n": 0}

            def flaky():
                calls["n"] += 1
                if calls["n"] == 1:
                    raise ValueError("bad projection")
                return orig()

            r.core.hud_proposal = flaky
            await asyncio.sleep(0.3)
            assert calls["n"] > 2 and not r.comp.safety._tick_task.done()

    run(go())


def test_home_unknown_until_a_fix_while_landed():
    from edith_companion.world.wiring import _GateWorld

    class Ad:
        home = None

    class W:
        def home(self, aid):
            return (1.0, 2.0)

    class C:
        world = W()
        adapters = {"drone1": Ad()}

    gw = _GateWorld(C())
    assert gw.home("drone1") is None                # never the first-telemetry guess
    C.adapters["drone1"].home = (40.0, -75.0)
    assert gw.home("drone1") == (40.0, -75.0)


def _bare_companion(tmp_path, monkeypatch, asr="off"):
    monkeypatch.setenv("EDITH_ASR", asr)
    cfg = CompanionConfig(ws_port=0, http_port=0, run_dir=tmp_path, perception=False,
                          tak="off", hud="real")
    return Companion(cfg, clock=ScaledClock(time.time_ns(), 1.0))


def test_alert_hook_errors_are_published_and_warning_invalidates(tmp_path, monkeypatch):
    """RUN-13: no silent suppress on the alert/safety paths; a WARNING from the alert engine
    (`safety.invalidate`) reaches `SafetyCore.on_warning` (C47)."""
    from edith_common.models import Feedback

    comp = _bare_companion(tmp_path, monkeypatch)
    errs, warned = [], []
    comp.bus.subscribe("wiring.error", lambda _t, m: errs.append(m))

    def boom(*a):
        raise RuntimeError("engine bug")

    comp.modules["alerts"].respond = boom
    comp.safety._emit("feedback", Feedback(track_id="trk-1", verb="dismiss", operator_id="op-1",
                                           method="voice", alert_id="al-1", ts_ms=1))
    assert [e["call"] for e in errs] == ["alerts.respond"]
    comp.safety.core.on_warning = lambda aid=None: warned.append(aid)
    comp.bus.publish("safety.invalidate", {"reason": "warning"})
    assert warned == ["warning"]
    comp.eventlog.close()


def test_asr_load_failure_is_reported(tmp_path, monkeypatch):
    """RUN-14: Moonshine present but failing to load → `voice.unavailable` + a HUD toast."""
    from edith_companion.voice import asr, models

    def broken():
        raise ImportError("onnxruntime is broken")

    monkeypatch.setattr(models, "missing", lambda name: None)
    monkeypatch.setattr(asr.LazyEngine, "moonshine",
                        classmethod(lambda cls: cls(broken, name="moonshine-test",
                                                    profile="written")))
    comp = _bare_companion(tmp_path, monkeypatch, asr="preload")
    seen = []
    comp.bus.subscribe("voice.unavailable", lambda _t, m: seen.append(m))

    async def go():
        await comp.start()
        await _until(lambda: seen, 5, "voice.unavailable")
        await comp.stop()

    run(go())
    assert "onnxruntime is broken" in seen[0]["reason"]
    assert comp.world.toast["text"] == "VOICE DOWN · USE TOUCH"


def test_hud_map_range_and_unparsed_presses(tmp_path):
    """`map one k` is `{kind: hud, verb: map, params: {range_m: 1000}}` and reaches the
    projector's map range; a say_again press (`parsed: null`) is SAY_AGAIN from the active
    session and ignored, without a core error, from a non-active one."""
    pytest.importorskip("edith_sim.mock.vehicle")

    async def go():
        async with Rig(tmp_path) as r:
            seen = {"intent": [], "outcome": [], "ignored": [], "error": []}
            r.comp.bus.subscribe("intent.parsed", lambda _t, m: seen["intent"].append(m))
            r.comp.bus.subscribe("safety.voice.outcome", lambda _t, m: seen["outcome"].append(m))
            r.comp.bus.subscribe("voice.ignored", lambda _t, m: seen["ignored"].append(m))
            for t in ("safety.error", "wiring.error"):
                r.comp.bus.subscribe(t, lambda _t, m: seen["error"].append(m))
            fg = await r.glasses()
            fg.say("map one k")
            await fg.flush()
            await fg.wait_state(lambda st: st.minimap.range_m == 1000, 5, include_existing=True)
            hud = seen["intent"][-1].parsed
            assert (hud.kind, hud.verb, hud.params.range_m) == ("hud", "map", 1000)
            fg.say("drone one scout")                              # no target: say_again
            await fg.flush()
            await _until(lambda: any(o["outcome"] == "SAY_AGAIN" for o in seen["outcome"]), 3,
                         "SAY_AGAIN")
            assert seen["intent"][-1].parsed is None
            fg2 = await r.glasses()                                # fg is no longer active
            fg.say("drone one scout")
            await fg.flush()
            await _until(lambda: seen["ignored"], 3, "ignored")
            assert seen["ignored"][-1]["kind"] is None and not seen["error"], seen
            await fg2.close()
            await fg.close()

    run(go())


def test_stops_from_any_session_promotion_and_replacement(tmp_path):
    """R2-1 / L33 (`scratchpad/review/safety/r2/latency.py`): the original glasses keep their
    stops while a newer session is active; a confirm or command from them never applies; when
    the newer (active) one closes the original is promoted, not left disconnected."""
    pytest.importorskip("edith_sim.mock.vehicle")

    async def go():
        async with Rig(tmp_path) as r:
            stops = []
            r.comp.bus.subscribe("safety.safety_stop", lambda _t, m: stops.append(m))
            ad = r.comp.adapters["drone1"]
            fg = await r.glasses()
            s1 = r.core.active_session
            await _until(lambda: "drone1" in r.comp.world.assets and ad.home is not None, 10,
                         "drone1 telemetry + home")
            pid = await r.card(fg, "drone one scout nai one")
            await asyncio.sleep(0.2)
            fg.say("confirm")
            await fg.flush()
            await _until(lambda: r.core.proposals[pid].state == "dispatched", 5, "dispatch")
            await _until(lambda: not r.comp.world.assets["drone1"].landed, 20, "airborne")
            fg2 = await r.glasses()                                # a 2nd client: active
            s2 = r.core.active_session
            assert s2 != s1
            n = len(r.out)
            fg.touch("triple_tap")                                 # from the non-active s1
            await fg.flush()
            await _until(lambda: len(stops) == 1, 3, "triple-tap stop from s1")
            await _until(lambda: any(x["cls"] == "SAFE" for x in r.out[n:]), 3, "hold on wire")
            fg.say("abort abort")                                  # spoken (text) stop from s1
            await fg.flush()
            await _until(lambda: len(stops) == 2, 3, "voice stop from s1")
            pid2 = await r.card(fg2, "drone one orbit nai two")
            await asyncio.sleep(0.2)
            fg.say("confirm")                                      # never from s1
            await fg.flush()
            fg.say("drone one return to base")
            await fg.flush()
            await asyncio.sleep(0.3)
            assert r.core.proposals[pid2].state == "await_confirm" and r.core.live.id == pid2
            await fg2.close()                                      # the active one closes
            await _until(lambda: r.core.active_session == s1, 3, "s1 promoted")
            assert r.core.connected
            assert r.core.proposals[pid2].state == "invalidated"   # I4
            pid3 = await r.card(fg, "drone one orbit nai two")
            await asyncio.sleep(0.2)
            fg.say("confirm")
            await fg.flush()
            await _until(lambda: r.core.proposals[pid3].state == "dispatched", 5, "s1 confirms")
            await fg.close()
            await _until(lambda: not r.core.connected, 3, "I4")
            assert not r.comp.safety.monitor.violations

    run(go(), 60)


def test_audio_stop_from_an_aborted_press_on_a_non_active_session(tmp_path, monkeypatch):
    """R2-1 + R2-2 on the shipped voice path: per-session VoiceService → safety_sink. An
    aborted press on a non-active session still stops; its confirm never applies."""
    from edith_common import binframe
    from edith_companion.voice import asr, models

    scripts = [["abort abort"], ["confirm"]]
    monkeypatch.setattr(models, "missing", lambda name: None)
    monkeypatch.setattr(asr.LazyEngine, "moonshine", classmethod(
        lambda cls: cls(lambda: asr.ScriptedEngine(scripts, words_every_ms=20),
                        name="scripted", profile="written")))
    monkeypatch.setenv("EDITH_ASR", "auto")
    cfg = CompanionConfig(ws_port=0, http_port=0, run_dir=tmp_path, perception=False,
                          tak="off", hud="real", token="t-" + "x" * 20)
    comp = Companion(cfg, clock=ScaledClock(time.time_ns(), 1.0))
    stops, finals, ignored = [], [], []
    comp.bus.subscribe("safety.safety_stop", lambda _t, m: stops.append(m))
    comp.bus.subscribe("voice.final", lambda _t, m: finals.append(m))
    comp.bus.subscribe("voice.ignored", lambda _t, m: ignored.append(m))

    async def press(fg, vs, reason, seq0):
        fg.enqueue("input.event", {"kind": "ptt_down", "gesture_seq": seq0, "pointer_count": 1,
                                   "held_ms": 300, "ctx": {}})
        fg.enqueue("voice.session.start", {"session_id": vs, "trigger": "ptt"})
        await fg.flush()
        for i in range(10):
            await fg.send_binary(binframe.pack(
                {"stream": "audio.up", "seq": i, "ts_ms": 1, "codec": "pcm_s16le", "sr": 16000,
                 "ch": 1, "preroll": i < 3}, bytes(640)))
        fg.enqueue("voice.session.stop", {"session_id": vs, "trigger": "ptt", "reason": reason})
        fg.enqueue("input.event", {"kind": "ptt_up", "gesture_seq": seq0 + 1,
                                   "pointer_count": 2})
        await fg.flush()

    async def go():
        await comp.start()
        try:
            fg1 = FakeGlasses(comp.gateway.ws_url, cfg.token, clock=comp.clock)
            await fg1.connect(3.0)
            fg2 = FakeGlasses(comp.gateway.ws_url, cfg.token, clock=comp.clock)
            await fg2.connect(3.0)
            await press(fg1, "vs-a", "second_pointer", 100)     # non-active + aborted
            await _until(lambda: len(stops) == 1, 5, "stop from the aborted non-active press")
            await press(fg1, "vs-b", "second_pointer", 200)     # "confirm": dropped
            await _until(lambda: len(finals) == 2, 5, "second final")
            await asyncio.sleep(0.1)
            assert len(stops) == 1 and ignored and ignored[-1]["kind"] != "safety_stop"
            assert finals[0]["aborted"] and not finals[0]["active"]
            await fg1.close()
            await fg2.close()
        finally:
            await comp.stop()

    run(go())


def test_companion_stop_is_exception_safe(tmp_path, monkeypatch):
    """RUN-1: a part that fails to stop never leaves the gateway or the event log open."""
    comp = _bare_companion(tmp_path, monkeypatch)

    async def boom():
        raise RuntimeError("safety stop bug")

    async def go():
        await comp.start()
        comp.safety.stop = boom
        await comp.stop()
        return comp.gateway._runners

    runners = asyncio.run(go())
    assert comp.eventlog._f.closed and all(r.server is None for r in runners)
    rows = (tmp_path / "events.jsonl").read_text()
    assert "companion.stopped" in rows and "safety stop bug" in rows
