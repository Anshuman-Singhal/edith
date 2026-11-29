"""Moonshine `AsrEngine` on Kokoro audio (needs `./edith fetch voice`)."""

from __future__ import annotations

import asyncio
import json

import pytest
from _voice_server import VoiceTestServer
from edith_companion.safety.confirm_rule import is_confirm_text
from edith_companion.voice import synth
from edith_companion.voice.replay import ReplayClient
from edith_companion.voice.suites import run_latency

pytestmark = pytest.mark.needs_data


def test_confirm_and_session_lines(engine, tts):
    r = engine.transcribe(synth.pad(tts.say("confirm", "af_heart")))
    assert is_confirm_text(r.text) and r.conf is None
    # a sentence, a pause, then "confirm": Moonshine splits the press into lines (C101)
    x = synth.pad(synth.concat(tts.say("Wait.", "am_michael"), tts.say("confirm", "am_michael"),
                               gap_ms=1200))
    r2 = engine.transcribe(x)
    assert len(r2.lines) >= 2 and not is_confirm_text(r2.text)
    assert engine.profile == "written" and engine.name.startswith("moonshine-voice-0.1.6")


def test_partials_and_command_over_ws(engine, tts):
    """A WAV streamed at real time over the real protocol → partials ≤2 Hz and a final that
    the D4 written profile parses."""
    from edith_companion.intent import interpret, summarize

    x = synth.pad(tts.say("drone two orbit two o'clock four hundred", "bf_emma"))

    async def go():
        async with VoiceTestServer(engine) as srv:
            async with ReplayClient(srv.url) as c:
                r = await c.press(x, realtime=True)
            return srv.svc.result(r.session_id), r

    res, r = asyncio.run(go())
    s = summarize(interpret(r.final_text, "written"))
    assert s["result"] == "ok" and s["verb"] == "orbit" and s["asset_ref"] == "drone2", r
    dur_s = res.audio_ms / 1000
    assert 1 <= len(r.partials) <= dur_s * 2 + 1
    assert res.preroll_frames == 15 and res.dropped == 0


@pytest.mark.slow
def test_latency_report(engine, tts, runs_dir):
    """PLAN §3.2: ASR final ≈170 ms; end of speech → final measured idle on this box."""
    rep = run_latency(engine, n_phrases=4)
    (runs_dir / "latency-idle.json").write_text(json.dumps(rep, indent=1))
    assert rep["n"] == 12
    assert rep["finalize_ms_p95"] < 1500           # well inside the voice §5 rule-5 grace
