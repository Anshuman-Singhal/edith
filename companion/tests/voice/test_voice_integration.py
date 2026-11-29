"""WAV → proposal → card_shown → WAV "confirm" → dispatch, over the real WS protocol, through the
real VoiceService + Moonshine + D4 parser + D3b SafetyCore, with the recording FakeAdapter
standing in for D3a/MockVehicle (the Mock version waits for the D3a gateway; docs/requests/c.md)."""

from __future__ import annotations

import asyncio

import pytest
import yaml
from _voice_server import VoiceTestServer
from edith_companion.intent import Gazetteer, ParseContext
from edith_companion.safety import SafetyConfig, SafetyCore
from edith_companion.safety.testing import (
    FakeAdapter,
    FakeClock,
    SimpleWorld,
    make_asset,
    make_draft,
)
from edith_companion.voice import models, synth
from edith_companion.voice.replay import ReplayClient
from edith_companion.voice.service import safety_sink

pytestmark = pytest.mark.needs_data


def _rig():
    clock = FakeClock()
    world = SimpleWorld(clock)
    world.add_asset(make_asset("drone1", 1))
    world.add_asset(make_asset("drone2", 2))
    log: list = []
    adapter = FakeAdapter(clock, world=world, instant=True)

    def resolver(intent):
        p = intent.parsed
        return make_draft(p.asset_ref, p.verb)

    core = SafetyCore(adapter, clock, lambda k, b: log.append((k, b)), world=world,
                      resolver=resolver, config=SafetyConfig())
    adapter.authorize = core.authorize_motion
    sc = yaml.safe_load((models.repo_root() / "scenarios/demo_vignette.yaml").read_text())
    pctx = ParseContext(gazetteer=Gazetteer.from_scenario(sc), heading_snapshot_deg=0.0)
    return clock, adapter, core, log, safety_sink(core, pctx)


def _events(log, kind):
    return [b for k, b in log if k == kind]


def test_wav_command_card_confirm_dispatch(engine, tts):
    clock, adapter, core, log, sink = _rig()
    cmd = synth.pad(tts.say("drone two orbit CP 3", "am_michael"))
    conf = synth.pad(tts.say("confirm", "af_heart"))
    lure = synth.pad(tts.say("confirmed", "af_heart"))

    async def go():
        async with VoiceTestServer(engine, core=core, on_final=sink) as srv:
            async with ReplayClient(srv.url) as c:
                r1 = await c.press(cmd, realtime=False)
                p = core.live
                assert p is not None, (r1.final_text, _events(log, "voice.outcome"))
                # confirm before the card is drawn: still PROPOSED
                early = await c.press(conf, ctx_proposal_id=p.id, realtime=False)
                await c.hud_event("card_shown", p.id)
                await asyncio.sleep(0.05)
                clock.advance(1200)                        # past the 600 ms lockout
                r_lure = await c.press(lure, ctx_proposal_id=p.id, realtime=False)
                motion_before = list(adapter.motion())
                r2 = await c.press(conf, ctx_proposal_id=p.id, realtime=False)
                await asyncio.sleep(0.05)
            return p, r1, early, r_lure, motion_before, r2

    p, r1, early, r_lure, motion_before, r2 = asyncio.run(go())
    assert p.draft.asset_id == "drone2" and "orbit" in r1.final_text.lower()
    rej = _events(log, "confirm.rejected")
    assert rej[0]["rule"] == 1 and "proposed" in rej[0]["reason"]   # card not drawn yet
    assert r_lure.final_text.lower().startswith("confirmed"), (r_lure, _events(log, "voice.outcome"))
    lure_out = [o for o in _events(log, "voice.outcome") if o["session_id"] == r_lure.session_id]
    assert [o["outcome"] for o in lure_out] in (["NOOP"], ["SAY_AGAIN"]), lure_out
    assert motion_before == []
    assert r2.final_text.strip(" .").lower() == "confirm"
    confs = _events(log, "confirmation")
    assert len(confs) == 1 and confs[0].proposal_id == p.id and confs[0].method == "ptt"
    assert confs[0].asr.text_norm == "confirm"
    mo = adapter.motion()
    assert mo and all(m["proposal_id"] == p.id and not m["blocked"] for m in mo)
    assert mo[0]["asset_id"] == "drone2" and "orbit" in [m["op"] for m in mo]
