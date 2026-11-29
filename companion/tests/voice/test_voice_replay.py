"""Replay-WAV client over the real WS protocol (interfaces §2–§3) against the in-test endpoint."""

from __future__ import annotations

import asyncio

import numpy as np
from _voice_server import VoiceTestServer
from edith_common import binframe
from edith_common.models import BinaryHeader
from edith_companion.voice.asr import ScriptedEngine
from edith_companion.voice.replay import ReplayClient


def test_press_protocol_and_preroll():
    pcm = np.zeros(16000, np.float32)              # 1.0 s -> 50 frames

    async def go():
        async with VoiceTestServer(ScriptedEngine([["Drone 1 status."]]), tail_ms=150) as srv:
            async with ReplayClient(srv.url, token="t") as c:
                assert c.hello.body.role == "companion"
                r = await c.press(pcm, ctx_proposal_id="prop-9", held_ms=400, realtime=False)
            return srv, r

    srv, r = asyncio.run(go())
    assert r.final_text == "Drone 1 status." and r.final_conf is None
    assert r.frames == 50 and r.preroll_frames == 20
    types = [e.type for e in srv.received]
    assert types == ["sys.hello", "input.event", "voice.session.start", "input.event",
                     "voice.session.stop"]
    hello = srv.received[0].body
    assert hello.role == "fake" and hello.token == "t"
    down, up = srv.received[1].body, srv.received[3].body
    assert (down.kind, down.held_ms, down.ctx.proposal_id) == ("ptt_down", 400, "prop-9")
    assert up.kind == "ptt_up"
    assert srv.received[2].body.trigger == "ptt"
    hdrs = []
    for b in srv.binary:
        h, p = binframe.unpack(b)                  # validates against BinaryHeader
        BinaryHeader.model_validate(h, strict=True)
        assert len(p) == 640 and h["codec"] == "pcm_s16le" and h["sr"] == 16000
        hdrs.append(h)
    assert [h["preroll"] for h in hdrs] == [True] * 20 + [False] * 30
    assert [h["seq"] for h in hdrs] == list(range(50))
    res = srv.svc.result(r.session_id)
    assert res.frames == 50 and res.preroll_frames == 20 and res.dropped == 0
    assert r.up_to_final_ms >= 150                 # the companion-side tail


def test_bt_press_and_realtime_pacing():
    pcm = np.zeros(16000 // 2, np.float32)         # 0.5 s

    async def go():
        async with VoiceTestServer(ScriptedEngine([["confirm"]]), tail_ms=0) as srv:
            async with ReplayClient(srv.url) as c:
                r = await c.press(pcm, held_ms=200, bt=True, realtime=True)
            return srv, r

    srv, r = asyncio.run(go())
    assert [e.body.kind for e in srv.received if e.type == "input.event"] == \
        ["bt_ptt_down", "bt_ptt_up"]
    assert srv.received[2].body.trigger == "bt_ptt"
    assert r.send_s >= 0.25                        # 15 live frames paced at 20 ms
    assert r.final_text == "confirm"
