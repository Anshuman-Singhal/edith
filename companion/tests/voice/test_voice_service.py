"""VoiceService unit tests (no models): audio.up framing, pre-roll, seq handling, partial rate
(≤2 Hz, C58), one final per press with the joined lines (C101), safety wiring."""

from __future__ import annotations

import asyncio

import pytest
from edith_common import binframe
from edith_common.clock import ScaledClock
from edith_common.models import VoiceFinal, VoicePartial, VoiceSessionStart, VoiceSessionStop
from edith_companion.voice.asr import ScriptedEngine
from edith_companion.voice.service import VoiceService, safety_sink

FRAME = bytes(640)


def frame(seq: int, preroll: bool = False, payload: bytes = FRAME, **hdr) -> bytes:
    h = {"stream": "audio.up", "seq": seq, "ts_ms": 1_795_000_000_000, "codec": "pcm_s16le",
         "sr": 16000, "ch": 1, "preroll": preroll, **hdr}
    return binframe.pack(h, payload)


class Rec:
    def __init__(self):
        self.out: list[tuple[str, object]] = []

    def __call__(self, kind, body):
        self.out.append((kind, body))

    def of(self, kind):
        return [b for k, b in self.out if k == kind]


def make(scripts, **kw):
    rec = Rec()
    kw.setdefault("tail_ms", 0)
    svc = VoiceService(ScriptedEngine(scripts, words_every_ms=kw.pop("words_every_ms", 100)),
                       rec, clock=ScaledClock(0, 1.0), **kw)
    return svc, rec


async def press(svc, sid, n_frames, *, n_pre=0, start_seq=0, pace=0.0, end="up"):
    await svc.on_session_start(VoiceSessionStart(session_id=sid, trigger="ptt"))
    for i in range(n_frames):
        await svc.on_audio(frame(start_seq + i, preroll=i < n_pre))
        if pace:
            await asyncio.sleep(pace)
    if end == "up":
        await svc.on_press_end()
    else:
        await svc.on_session_stop(VoiceSessionStop(session_id=sid, trigger="ptt"))
    return await svc.wait_final(sid, 5)


def test_final_joined_lines_and_preroll():
    async def go():
        svc, rec = make([["Drone 2 orbit NAI 2.", "Radius 150."]])
        res = await press(svc, "s1", 60, n_pre=15)
        await svc.close()
        return res, rec

    res, rec = asyncio.run(go())
    finals = rec.of("voice.final")
    assert len(finals) == 1 and isinstance(finals[0], VoiceFinal)
    assert finals[0].text == "Drone 2 orbit NAI 2. Radius 150." and finals[0].conf is None
    assert res.lines == ["Drone 2 orbit NAI 2.", "Radius 150."]
    assert res.frames == 60 and res.preroll_frames == 15 and res.audio_ms == pytest.approx(1200)
    assert res.end_to_final_ms is not None


def test_partials_rate_capped_at_2hz():
    async def go():
        clock = ScaledClock(0, 1.0)
        rec = Rec()
        svc = VoiceService(ScriptedEngine([["one two three four five six seven eight nine ten "
                                            "eleven twelve"]], words_every_ms=20),
                           rec, clock=clock, tail_ms=0)
        await svc.on_session_start(VoiceSessionStart(session_id="s", trigger="ptt"))
        times = []
        n0 = 0
        for i in range(75):                        # 1.5 s of audio, paced at real time
            await svc.on_audio(frame(i))
            await asyncio.sleep(0.02)
            if len(rec.of("voice.partial")) > n0:
                n0 = len(rec.of("voice.partial"))
                times.append(clock.now_ms())
        await svc.on_press_end()
        await svc.wait_final("s", 5)
        await svc.close()
        return rec, times

    rec, times = asyncio.run(go())
    parts = rec.of("voice.partial")
    assert parts and all(isinstance(p, VoicePartial) for p in parts)
    assert len(parts) <= 4                         # 1.5 s at ≤2 Hz (+1 for the first)
    assert all(b - a >= 500 for a, b in zip(times, times[1:], strict=False))


def test_seq_duplicates_late_and_gaps():
    async def go():
        svc, rec = make([["x"]])
        await svc.on_session_start(VoiceSessionStart(session_id="s", trigger="ptt"))
        for seq in [0, 1, 1, 2, 0, 5, 6]:          # dup 1, late 0, gap 3-4
            await svc.on_audio(frame(seq))
        await svc.on_press_end()
        r = await svc.wait_final("s", 5)
        await svc.close()
        return r

    r = asyncio.run(go())
    assert r.frames == 5 and r.dropped == 2 and r.gap_filled == 2
    assert r.audio_ms == pytest.approx(7 * 20)


def test_bad_frames_rejected():
    async def go():
        svc, rec = make([["x"]])
        await svc.on_session_start(VoiceSessionStart(session_id="s", trigger="ptt"))
        await svc.on_audio(b"\x00\x00")                                   # truncated
        await svc.on_audio(frame(0, sr=48000))                            # wrong rate
        await svc.on_audio(binframe.pack({"stream": "audio.up", "seq": 1, "ts_ms": 1,
                                          "codec": "jpeg"}, b"\xff\xd8"))
        await svc.on_audio(binframe.pack({"stream": "video.up", "seq": 2, "ts_ms": 1,
                                          "codec": "jpeg"}, b"\xff\xd8"))  # not ours: ignored
        await svc.on_audio(frame(3))
        await svc.on_press_end()
        r = await svc.wait_final("s", 5)
        await svc.close()
        return svc, r

    svc, r = asyncio.run(go())
    assert svc.stats["bad_frames"] == 3 and r.frames == 1


def test_session_stop_ends_and_text_trigger_ignored():
    async def go():
        svc, rec = make([["confirm"]])
        await svc.on_session_start(VoiceSessionStart(session_id="t", trigger="text"))
        assert svc.active is None
        r = await press(svc, "s", 10, end="stop")
        await svc.close()
        return r, rec

    r, rec = asyncio.run(go())
    assert r.text == "confirm" and len(rec.of("voice.final")) == 1


def test_new_press_ends_previous_and_late_frames_dropped():
    async def go():
        svc, rec = make([["first"], ["second"]])
        await svc.on_session_start(VoiceSessionStart(session_id="a", trigger="ptt"))
        await svc.on_audio(frame(0))
        await svc.on_session_start(VoiceSessionStart(session_id="b", trigger="bt_ptt"))
        await svc.on_audio(frame(1))
        await svc.on_press_end()
        ra = await svc.wait_final("a", 5)
        rb = await svc.wait_final("b", 5)
        await svc.close()
        return ra, rb, rec

    ra, rb, rec = asyncio.run(go())
    assert (ra.text, ra.frames) == ("first", 1)
    assert (rb.text, rb.frames, rb.trigger) == ("second", 1, "bt_ptt")
    assert [f.session_id for f in rec.of("voice.final")] == ["a", "b"]


def test_orphan_frames_attach_to_next_start():
    async def go():
        svc, rec = make([["x"]])
        for i in range(5):                          # pre-roll raced ahead of session.start
            await svc.on_audio(frame(i, preroll=True))
        r = await press(svc, "s", 3, start_seq=5)
        await svc.close()
        return r

    r = asyncio.run(go())
    assert r.frames == 8 and r.preroll_frames == 5


def test_tail_waits_for_trailing_frames():
    async def go():
        svc, rec = make([["x"]], tail_ms=150)
        await svc.on_session_start(VoiceSessionStart(session_id="s", trigger="ptt"))
        await svc.on_audio(frame(0))
        await svc.on_press_end()
        await asyncio.sleep(0.05)
        await svc.on_audio(frame(1))                # inside the 150 ms tail: kept
        r = await svc.wait_final("s", 5)
        await svc.on_audio(frame(2))                # after the final: orphan, not counted
        await svc.close()
        return r

    r = asyncio.run(go())
    assert r.frames == 2 and r.end_to_final_ms >= 140


def test_reset_abandons_without_final():
    async def go():
        svc, rec = make([["x"]])
        await svc.on_session_start(VoiceSessionStart(session_id="s", trigger="ptt"))
        await svc.on_audio(frame(0))
        await svc.reset()
        await asyncio.sleep(0.05)
        await svc.close()
        return rec

    assert asyncio.run(go()).of("voice.final") == []


def test_safety_sink_feeds_lines_then_intent():
    calls, snrs = [], []

    class Core:
        def on_voice_line(self, sid, text, conf=None, *, snr_db=None):
            calls.append(("line", sid, text))
            snrs.append(snr_db)

        def on_intent(self, intent):
            calls.append(("intent", intent.session_id, intent.utterance.text,
                          intent.utterance.engine, intent.parsed.kind))

    async def go():
        svc, rec = make([["And then you confirm it.", "Confirm."]],
                        on_final=safety_sink(Core()))
        await press(svc, "s", 5)
        await svc.close()

    asyncio.run(go())
    assert calls[:2] == [("line", "s", "And then you confirm it."), ("line", "s", "Confirm.")]
    assert calls[2][:4] == ("intent", "s", "And then you confirm it. Confirm.", "scripted")
    assert len(snrs) == 2 and snrs[0] is not None and snrs[0] == snrs[1]   # L28: press SNR


def test_final_reaches_the_safety_sink_before_a_stalled_emit():
    """SAF-4: a client that stops reading must never delay the safety sink (a spoken STOP)."""
    seen: list[str] = []
    gate = asyncio.Event()

    async def stalled_emit(kind, body):
        await gate.wait()                           # the broadcast never drains

    async def go():
        svc = VoiceService(ScriptedEngine([["all stop"]], words_every_ms=100), stalled_emit,
                           clock=ScaledClock(0, 1.0), tail_ms=0,
                           on_final=lambda r: seen.append(r.text))
        await svc.on_session_start(VoiceSessionStart(session_id="s", trigger="ptt"))
        for i in range(5):
            await svc.on_audio(frame(i))
        await svc.on_press_end()
        r = await svc.wait_final("s", 2)
        gate.set()
        await svc.close()
        return r

    r = asyncio.run(go())
    assert r is not None and seen == ["all stop"]


@pytest.mark.parametrize("reason", ["second_pointer", "slide", "cancel", "wear", "pause",
                                    "redown", "early_up", "link", "key_lost", "unknown"])
def test_aborted_press_final_is_marked_aborted(reason):
    """GLS-2/L32: a `voice.session.stop` with a cancel reason finalizes the press at once and
    marks it `aborted` (the sink then applies only a stop), even with a trailing ptt_up."""
    seen = []

    async def go():
        svc, rec = make([["confirm"]], on_final=seen.append)
        await svc.on_session_start(VoiceSessionStart(session_id="s", trigger="ptt"))
        for i in range(5):
            await svc.on_audio(frame(i))
        await svc.on_session_stop(VoiceSessionStop(session_id="s", trigger="ptt",
                                                   reason=reason))
        await svc.on_press_end()                     # the trailing ptt_up
        await asyncio.sleep(0.2)
        await svc.close()
        return rec, svc

    rec, svc = asyncio.run(go())
    assert [(r.text, r.aborted) for r in seen] == [("confirm", True)]
    assert len(rec.of("voice.final")) == 1 and svc.stats["aborted"] == 1


def test_abort_after_up_still_marks_aborted():
    seen = []

    async def go():
        svc, rec = make([["confirm"]], tail_ms=150, on_final=seen.append)
        await svc.on_session_start(VoiceSessionStart(session_id="s", trigger="ptt"))
        await svc.on_audio(frame(0))
        await svc.on_press_end()
        await svc.on_session_stop(VoiceSessionStop(session_id="s", trigger="ptt",
                                                   reason="second_pointer"))
        await asyncio.sleep(0.3)
        await svc.close()

    asyncio.run(go())
    assert [r.aborted for r in seen] == [True]


def test_abort_open_finalizes_open_presses_as_aborted():
    """The glasses session dropped mid-press: the press still reaches the sink, stop-only."""
    seen = []

    async def go():
        svc, rec = make([["abort abort"]], on_final=seen.append)
        await svc.on_session_start(VoiceSessionStart(session_id="s", trigger="ptt"))
        for i in range(5):
            await svc.on_audio(frame(i))
        svc.abort_open()
        await svc.drain(2)
        await svc.close()

    asyncio.run(go())
    assert [(r.text, r.aborted) for r in seen] == [("abort abort", True)]


@pytest.mark.parametrize("reason", ["up", "second_pointer", "slide", "cancel", "wear"])
@pytest.mark.parametrize("text,stops", [("abort abort", 1), ("confirm", 0),
                                        ("drone one return to base", 0)])
def test_safety_sink_on_an_aborted_press_stops_but_never_confirms(reason, text, stops):
    """R2-2 (L32): a spoken STOP in an aborted press still stops; a confirm or a command from
    it never applies (`scratchpad/review/safety/r2/abort_stop.py`)."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "safety"))
    from _c_safety import Harness

    h = Harness()
    pid = h.open_card("drone1", "orbit")

    async def go():
        svc, _rec = make([[text]], on_final=safety_sink(h.core))
        await svc.on_session_start(VoiceSessionStart(session_id="s", trigger="ptt"))
        for i in range(10):
            await svc.on_audio(frame(i))
        await svc.on_session_stop(VoiceSessionStop(session_id="s", trigger="ptt", reason=reason))
        await svc.on_press_end()
        await asyncio.sleep(0.3)
        await svc.close()

    asyncio.run(go())
    want = stops if reason != "up" else int(text == "abort abort")
    assert len(h.events("safety_stop")) == want
    assert h.events("confirmation") == []
    if text != "abort abort":
        assert h.state(pid) == "await_confirm"
