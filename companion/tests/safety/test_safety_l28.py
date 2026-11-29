"""L28 interim lure-bar ruling: the press-SNR noise gate on voice confirm, touch confirm still
works, and the `confer` / `confirm over` / `confirm out` decoys are rejected."""

from __future__ import annotations

import math

import pytest
from _c_safety import Harness
from edith_common.models import InputEvent, VoiceSessionStart
from edith_companion.safety import confirm_rule as cr
from edith_companion.safety.testing import make_intent
from hypothesis import given
from hypothesis import strategies as st


def voice_confirm(h: Harness, snr_db: float | None, text: str = "Confirm.") -> str:
    """A PTT press whose ASR line carries the VoiceService's press SNR estimate."""
    sid = f"vs-snr-{len(h.log)}"
    p = h.core.live
    h.core.on_input(InputEvent(kind="ptt_down", gesture_seq=900 + len(h.log), pointer_count=1,
                               held_ms=300, ctx={"proposal_id": p.id}))
    h.core.on_voice_session(VoiceSessionStart(session_id=sid, trigger="ptt"))
    h.advance(600)
    h.core.on_input(InputEvent(kind="ptt_up", gesture_seq=901 + len(h.log), pointer_count=1))
    h.advance(200)
    h.core.on_voice_line(sid, text, None, snr_db=snr_db)
    h.core.on_intent(make_intent(text, session_id=sid, kind="response", verb="confirm"))
    return sid


# ------------------------------------------------------------------ pure rule
def _views(snr_db, method="ptt", lines=("Confirm.",), duration_ms=None):
    t = 1_000_000
    p = cr.ProposalView("p", "n", "await_confirm", t, 1, t + 600, t + 10_000,
                        ("voice", "touch_temple", "touch_companion"))
    start = t + 1_000
    pr = cr.PressView(method, start, "p", start + 800, 1 if method != "touch_companion" else None,
                      duration_ms, tuple(lines), start + 1_000, None, None, snr_db)
    return p, pr


@given(st.floats(min_value=-100, max_value=100, allow_nan=False))
def test_gate_threshold_property(snr):
    p, pr = _views(snr)
    v = cr.evaluate(p, pr, nonce="n", active_gen=1, cfg=cr.RuleConfig(temple_enabled=True))
    assert v.ok == (snr >= cr.VOICE_SNR_MIN_DB)
    if not v.ok:
        assert v.rule == 6 and v.reason.startswith(cr.TOO_LOUD)


@given(st.floats(allow_nan=True, allow_infinity=True) | st.none(),
       st.sampled_from(["two_finger_hold", "touch_companion"]))
def test_gate_never_applies_to_touch(snr, method):
    p, pr = _views(snr, method=method, lines=(), duration_ms=1_200)
    assert cr.evaluate(p, pr, nonce="n", active_gen=1,
                       cfg=cr.RuleConfig(temple_enabled=True)).ok


@given(st.floats(allow_nan=True, allow_infinity=True) | st.none(),
       st.sampled_from(["Confirm.", "confirmed", "Confer.", "Confirm, over.", "yes"]))
def test_gate_only_makes_confirm_harder(snr, text):
    """L26/L28: with the gate on, a voice press confirms only if it would without the gate."""
    p, pr = _views(snr, lines=(text,))
    on = cr.evaluate(p, pr, nonce="n", active_gen=1).ok
    off = cr.evaluate(p, pr, nonce="n", active_gen=1, cfg=cr.RuleConfig(voice_snr_min_db=None)).ok
    assert not on or off
    if snr is not None and not (snr >= cr.VOICE_SNR_MIN_DB):
        assert not on


def test_nan_snr_is_refused_and_none_is_not_gated():
    p, pr = _views(math.nan)
    assert not cr.evaluate(p, pr, nonce="n", active_gen=1).ok
    p, pr = _views(None)                       # headless text: no audio, no estimate
    assert cr.evaluate(p, pr, nonce="n", active_gen=1).ok


@pytest.mark.parametrize("t", ["confer", "Confer.", "confirm over", "Confirm, over.",
                               "confirm out", "Confirm, out."] + list(cr.DECOYS))
def test_l28_decoys_rejected(t):
    assert not cr.is_confirm_text(t)
    p, pr = _views(40.0, lines=(t,))
    v = cr.evaluate(p, pr, nonce="n", active_gen=1)
    assert (v.ok, v.rule) == (False, 6)


def test_decoys_in_closed_grammar():
    from edith_companion.voice import models

    g = models.lock()["vosk"]["grammar"]
    for d in ("confer", "confirm over", "confirm out"):
        assert d in cr.DECOYS and d in g


# ------------------------------------------------------------------ core
def test_core_too_loud_keeps_card_and_toasts():
    h = Harness()
    pid = h.open_card()
    voice_confirm(h, 6.5)
    assert h.state(pid) == "await_confirm" and h.adapter.motion() == []
    rej = h.events("confirm.rejected")
    assert rej and rej[-1]["rule"] == 6 and rej[-1]["reason"].startswith(cr.TOO_LOUD)
    assert "TOO LOUD · TAP TO CONFIRM" in h.toasts()


def test_core_quiet_voice_confirm_dispatches():
    h = Harness()
    pid = h.open_card()
    voice_confirm(h, 18.0)
    assert h.state(pid) == "dispatched" and h.adapter.motion()
    assert "TOO LOUD · TAP TO CONFIRM" not in h.toasts()


def test_core_lowest_line_snr_counts():
    h = Harness()
    pid = h.open_card()
    p = h.core.live
    h.core.on_input(InputEvent(kind="ptt_down", gesture_seq=1, pointer_count=1, held_ms=300,
                               ctx={"proposal_id": p.id}))
    h.core.on_voice_session(VoiceSessionStart(session_id="two", trigger="ptt"))
    h.advance(500)
    h.core.on_input(InputEvent(kind="ptt_up", gesture_seq=2, pointer_count=1))
    h.core.on_voice_line("two", "Confirm.", snr_db=30.0)
    h.core.on_voice_line("two", "", snr_db=4.0)
    h.core.on_intent(make_intent("Confirm.", session_id="two", kind="response", verb="confirm"))
    assert h.state(pid) == "await_confirm"


def test_touch_companion_confirms_after_too_loud():
    h = Harness()
    pid = h.open_card()
    voice_confirm(h, 3.0)
    assert h.state(pid) == "await_confirm"
    down = h.clock.t
    h.advance(1_100)
    assert h.core.on_touch_companion(pid, h.core.live.f["nonce"], down)
    assert h.state(pid) == "dispatched" and h.adapter.motion()


def test_two_finger_hold_confirms_after_too_loud():
    h = Harness(temple_enabled=True)
    pid = h.open_card()
    voice_confirm(h, 0.0)
    assert h.state(pid) == "await_confirm"
    h.advance(1_500)
    h.two_finger(1_200)
    assert h.state(pid) == "dispatched"
