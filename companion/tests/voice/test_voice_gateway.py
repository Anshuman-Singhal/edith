"""Replay-WAV client against the REAL WS-B gateway (D3a), with the VoiceService wired over the bus
the way docs/requests/c.md asks WS-B to wire it (`glasses.*` topics → VoiceService → broadcast)."""

from __future__ import annotations

import asyncio
import time

import numpy as np
import pytest
from edith_common.clock import ScaledClock
from edith_companion.bus import Bus
from edith_companion.config import CompanionConfig
from edith_companion.gateway import Gateway
from edith_companion.voice import synth
from edith_companion.voice.asr import ScriptedEngine
from edith_companion.voice.replay import ReplayClient
from edith_companion.voice.service import VoiceService
from edith_companion.world import World


def wire(bus: Bus, gw: Gateway, svc_holder: list, engine, clock):
    """The bus wiring WS-B is asked to add (sync bus callbacks; non-blocking service calls)."""

    async def down(kind, body):
        await gw.broadcast(kind, body)

    def svc() -> VoiceService:
        if not svc_holder:
            svc_holder.append(VoiceService(engine, down, clock=clock))
        return svc_holder[0]

    bus.subscribe("glasses.voice.session.start", lambda _t, r: svc().start_session(r["body"]))
    bus.subscribe("glasses.voice.session.stop", lambda _t, r: svc().stop_session(r["body"]))
    bus.subscribe("glasses.binary.audio.up",
                  lambda _t, r: svc().audio_frame(r["header"], r["payload"]))
    bus.subscribe("glasses.input.event",
                  lambda _t, r: svc().press_end() if r["body"].kind in ("ptt_up", "bt_ptt_up")
                  else None)


async def _press(tmp_path, engine, pcm, **kw):
    cfg = CompanionConfig(ws_port=0, http_port=0, run_dir=tmp_path, hud="minimal")
    bus = Bus()
    clock = ScaledClock(time.time_ns(), 1.0)
    gw = Gateway(cfg, bus, World(bus=bus), clock)
    holder: list = []
    wire(bus, gw, holder, engine, clock)
    await gw.start()
    try:
        async with ReplayClient(gw.ws_url, token=cfg.token) as c:
            r = await c.press(pcm, **kw)
    finally:
        if holder:
            await holder[0].close()
        await gw.stop()
    return r, holder[0]


def test_replay_through_real_gateway(tmp_path):
    pcm = np.zeros(16000, np.float32)
    r, svc = asyncio.run(_press(tmp_path, ScriptedEngine([["Drone 1 status."]]), pcm,
                                held_ms=300, realtime=False))
    assert r.final_text == "Drone 1 status."
    res = svc.result(r.session_id)
    # every frame (pre-roll included) arrived after ptt_down, so the gateway's PTT window kept it
    assert res.frames == 50 and res.preroll_frames == 15 and res.dropped == 0


@pytest.mark.needs_data
def test_moonshine_through_real_gateway(tmp_path, engine, tts):
    pcm = synth.pad(tts.say("drone one orbit CP 3", "af_heart"))
    r, svc = asyncio.run(_press(tmp_path, engine, pcm, realtime=True))
    assert "orbit" in r.final_text.lower() and "cp" in r.final_text.lower(), r
    assert r.up_to_final_ms is not None and r.up_to_final_ms < 1500
