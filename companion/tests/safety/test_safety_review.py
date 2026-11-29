"""Review round 1 (review/safety.md): stop path, sessions, dispatch errors, panel presses."""

from __future__ import annotations

import pytest
from _c_safety import Harness
from edith_common.models import Execution
from edith_companion.safety import SafetyConfig, SafetyCore
from edith_companion.safety.gate import GateConfig
from edith_companion.safety.testing import LAT0, LON0, make_draft, make_intent, make_track


def holds(h):
    return [c for c in h.adapter.calls if c["op"] == "hold"]


def stops(h):
    return h.events("safety_stop")


# ------------------------------------------------------------------ SAF-1
def test_triple_tap_after_reconnect_stops_again():
    h = Harness()
    h.tap("triple_tap", 7)                           # rehearsal: gesture #7 is the STOP
    h.core.on_glasses_disconnect()
    h.core.on_glasses_connect()                      # app restarted: seq counter restarts
    pid = h.open_card()
    h.confirm()
    assert h.state(pid) == "dispatched"
    h.tap("triple_tap", 7)                           # live run: gesture #7 again
    assert len(stops(h)) == 2
    assert not h.core.authorize_motion("drone1", pid)


def test_single_tap_after_reconnect_is_not_a_stop():
    h = Harness()
    h.tap("tap", 3)
    h.tap("tap", 3)
    h.core.on_glasses_disconnect()
    h.core.on_glasses_connect()
    h.tap("tap", 3)
    assert stops(h) == []


# ------------------------------------------------------------------ SAF-2 / SAF-12
def _wedge(h):
    """Second dispatch on drone1: cancel_tasks raises once (a port bug)."""
    h.open_card("drone1", "orbit")
    h.confirm()
    pid2 = h.open_card("drone1", "goto")
    orig = h.adapter.cancel_tasks

    def boom(aid):
        h.adapter.cancel_tasks = orig
        raise RuntimeError("cancel_tasks failed")

    h.adapter.cancel_tasks = boom
    h.confirm()
    return pid2


def test_dispatch_error_invalidates_and_never_wedges():
    h = Harness()
    pid2 = _wedge(h)
    assert h.state(pid2) == "invalidated" and h.core.live is None
    assert not h.core.authorize_motion("drone1", pid2)
    assert any("NOT SENT" in t for t in h.toasts())
    assert not h.monitor.violations


@pytest.mark.parametrize("how", ["tick", "voice", "triple_tap", "hold_all"])
def test_stops_work_after_a_dispatch_error(how):
    h = Harness()
    _wedge(h)
    h.clock.advance(11_000)
    n = len(holds(h))
    {"tick": h.core.tick,
     "voice": lambda: h.press("abort abort", kind="safety_stop"),
     "triple_tap": lambda: h.tap("triple_tap", 99),
     "hold_all": lambda: h.core.stop("all", "companion")}[how]()
    if how != "tick":
        assert len(stops(h)) == 1 and len(holds(h)) == n + 2


def test_stop_survives_a_wedged_confirmed_card():
    """Even a card stuck in `confirmed` never blocks a stop (supersede comes last)."""
    h = Harness()
    pid = h.open_card()
    p = h.core.proposals[pid]
    p.f["state"] = "confirmed"                       # what a crash mid-dispatch left behind
    h.clock.advance(11_000)
    h.core.tick()
    h.tap("triple_tap", 1)
    assert len(stops(h)) == 1 and len(holds(h)) == 2
    assert h.core.live is None


def test_one_bad_asset_never_blocks_the_other_holds():
    h = Harness()
    orig = h.adapter.hold

    def hold(aid, *, stop_id):
        if aid == "drone1":
            raise KeyError("drone1")                 # a world asset with no adapter
        return orig(aid, stop_id=stop_id)

    h.adapter.hold = hold
    ss = h.core.stop("all", "companion")
    assert [c["asset_id"] for c in holds(h)] == ["drone2"]
    assert ss.asset_ids == ["drone2"]
    assert "D1 HOLD NOT SENT · ERROR" in h.toasts()


def test_cancel_error_never_blocks_the_hold():
    h = Harness()

    def boom(aid):
        raise RuntimeError("cancel failed")

    h.adapter.cancel_tasks = boom
    h.tap("triple_tap", 4)
    assert len(holds(h)) == 2


def test_triple_tap_beats_a_composed_step_that_just_came_due():
    h = Harness(landed=(True, False), instant=False)
    h.open_card("drone1", "orbit")
    h.confirm()
    assert h.adapter.ops("drone1") == ["arm", "takeoff"]
    h.world.update_asset("drone1", armed=True, landed=False, alt_agl_m=60.0)
    h.tap("triple_tap", 9)                           # before the next tick
    h.advance(1000)
    assert "orbit" not in h.adapter.ops("drone1")


def test_composed_step_error_cancels_the_task():
    h = Harness(landed=(True, False), instant=False)
    pid = h.open_card("drone1", "orbit")
    h.confirm()

    def orbit(*a, **k):
        raise RuntimeError("adapter bug")

    h.adapter.orbit = orbit
    h.world.update_asset("drone1", armed=True, landed=False, alt_agl_m=60.0)
    h.advance(100)
    assert not h.core.authorize_motion("drone1", pid)
    assert "D1 TASK FAILED" in h.toasts()
    h.tap("triple_tap", 2)
    assert len(stops(h)) == 1


# ------------------------------------------------------------------ SAF-3
def _ao_harness():
    d = 0.004
    ao = ((LAT0 - d, LON0 - d), (LAT0 - d, LON0 + d), (LAT0 + d, LON0 + d), (LAT0 + d, LON0 - d))
    h = Harness()
    h.core = SafetyCore(h.adapter, h.clock, h._emit, world=h.world, monitor=h.monitor,
                        config=SafetyConfig(gate=GateConfig(ao_polygon=ao, geofence_polygon=ao)))
    h.adapter.authorize = h.core.authorize_motion
    return h


def test_observe_frozen_target_is_gate_checked():
    h = _ao_harness()
    h.world.tracks["trk-1"] = make_track("trk-1", lat=LAT0 + 0.002, lon=LON0 + 0.002,
                                         last_seen_ms=h.clock.t)
    dr = make_draft("drone1", "observe", track_id="trk-1", lat=LAT0 + 0.002, lon=LON0 + 0.002)
    h.press("drone1 observe", kind="command", verb="observe", asset_ref="drone1", ctx=None,
            draft=dr)
    pid = h.core.live.id
    h.card_shown(pid)
    h.advance(1000)
    h.world.tracks["trk-1"] = make_track("trk-1", lat=LAT0 + 0.03, lon=LON0 + 0.002,
                                         last_seen_ms=h.clock.t)  # drove 3 km out of the AO
    h.confirm()
    assert h.state(pid) == "invalidated"
    assert "NOT SENT — OUTSIDE AO" in h.toasts()
    assert h.adapter.motion() == []


# ------------------------------------------------------------------ SAF-5
def test_late_close_of_a_stale_session_is_ignored():
    h = Harness()
    h.core.on_glasses_connect("s1")
    h.core.on_glasses_connect("s2")                  # the glasses reconnected
    h.core.on_glasses_disconnect("s1")               # s1's dead socket closes late
    assert h.core.connected and h.core.active_session == "s2"
    pid = h.open_card()
    h.confirm()
    assert h.state(pid) == "dispatched"
    h.core.on_glasses_disconnect("s2")
    assert not h.core.connected


# ------------------------------------------------------------------ SAF-6
def test_failed_hold_is_surfaced():
    h = Harness()
    ss = h.core.stop("all", "voice")
    assert "ALL HOLD" in h.toasts()
    h.core.on_execution(Execution(exec_id="x1", proposal_id=None, stop_id=ss.stop_id,
                                  asset_id="drone2", step_idx=0, verb="hold", status="failed",
                                  detail="no COMMAND_ACK for 176", ts_ms=h.clock.t))
    assert any(t.startswith("D2 HOLD FAILED") for t in h.toasts())
    assert [p["tier"] for p in h.events("toast") if "HOLD FAILED" in p["text"]] == ["warning"]
    assert [x["asset_id"] for x in h.events("hold_failed")] == ["drone2"]


# ------------------------------------------------------------------ SAF-8 / L29
def _panel(h, text, *, kind="response", verb=None, draft=None, sid="vs-panel-1"):
    it = make_intent(text, session_id=sid, kind=kind, verb=verb)
    return h.core.on_panel_text(sid, text, it, draft=draft)


def test_panel_confirm_is_refused_with_the_hint():
    h = Harness()
    pid = h.open_card()
    assert _panel(h, "confirm", verb="confirm") is False
    assert h.state(pid) == "await_confirm" and h.events("confirmation") == []
    assert any("confirm on the glasses, or /touch" in t.lower() for t in h.toasts())
    assert h.adapter.motion() == []


def test_panel_command_proposes_and_stop_stops():
    h = Harness()
    d = make_draft("drone1", "orbit")
    assert _panel(h, "drone one orbit", kind="command", verb="orbit", draft=d)
    assert h.core.live is not None
    it = make_intent("all stop", session_id="vs-panel-2", kind="safety_stop")
    h.core.on_panel_text("vs-panel-2", "all stop", it)
    assert len(stops(h)) == 1


def test_panel_text_never_ends_an_open_glasses_press():
    from edith_common.models import InputEvent, VoiceSessionStart

    h = Harness()
    pid = h.open_card()
    h.core.on_input(InputEvent(kind="ptt_down", gesture_seq=50, pointer_count=1, held_ms=300,
                               ctx={"proposal_id": pid}))
    h.core.on_voice_session(VoiceSessionStart(session_id="vs-g", trigger="ptt"))
    _panel(h, "say again", verb="say_again")         # typed while the operator holds PTT
    assert "ptt" in h.core._open and h.core._open["ptt"].end_recv_ms is None
    h.core.on_voice_line("vs-g", "confirm")
    h.core.on_input(InputEvent(kind="ptt_up", gesture_seq=51, pointer_count=1))
    h.core.on_intent(make_intent("confirm", session_id="vs-g", verb="confirm"))
    assert h.state(pid) == "dispatched"


# ------------------------------------------------------------------ GLS-2
@pytest.mark.parametrize("reason", ["second_pointer", "slide", "cancel", "wear", "pause",
                                    "redown", "link", "key_lost", "early_up", "tap", "bogus"])
def test_aborted_press_never_confirms(reason):
    from edith_common.models import InputEvent, VoiceSessionStart, VoiceSessionStop

    h = Harness()
    pid = h.open_card()
    h.core.on_input(InputEvent(kind="ptt_down", gesture_seq=60, pointer_count=1, held_ms=300,
                               ctx={"proposal_id": pid}))
    h.core.on_voice_session(VoiceSessionStart(session_id="vs-a", trigger="ptt"))
    h.core.on_voice_session(VoiceSessionStop(session_id="vs-a", trigger="ptt", reason=reason))
    h.core.on_input(InputEvent(kind="ptt_up", gesture_seq=60, pointer_count=2))
    h.core.on_voice_line("vs-a", "confirm")         # a late ASR line for the aborted press
    h.core.on_intent(make_intent("confirm", session_id="vs-a", verb="confirm"))
    assert h.state(pid) == "await_confirm" and h.events("confirmation") == []


@pytest.mark.parametrize("reason", [None, "up", "key_up", "cap"])
def test_submitting_stop_reasons_still_confirm(reason):
    from edith_common.models import InputEvent, VoiceSessionStart, VoiceSessionStop

    h = Harness()
    pid = h.open_card()
    h.core.on_input(InputEvent(kind="ptt_down", gesture_seq=61, pointer_count=1, held_ms=300,
                               ctx={"proposal_id": pid}))
    h.core.on_voice_session(VoiceSessionStart(session_id="vs-b", trigger="ptt"))
    h.core.on_voice_session(VoiceSessionStop(session_id="vs-b", trigger="ptt", reason=reason))
    h.core.on_input(InputEvent(kind="ptt_up", gesture_seq=61, pointer_count=1))
    h.core.on_voice_line("vs-b", "confirm")
    h.core.on_intent(make_intent("confirm", session_id="vs-b", verb="confirm"))
    assert h.state(pid) == "dispatched"


# ------------------------------------------------------------------ RUN-7
def _hud_state(h):
    hp = h.core.hud_proposal()
    return hp["state"] if hp else None


def test_card_after_confirm_shows_sent_then_acked_then_clears():
    h = Harness()
    pid = h.open_card()
    assert _hud_state(h) == "await_confirm"
    h.confirm()
    assert h.state(pid) == "dispatched" and _hud_state(h) == "sent"
    assert h.core.hud_proposal()["proposal_id"] == pid
    h.core.on_execution(Execution(exec_id="a1", proposal_id=pid, asset_id="drone1", step_idx=0,
                                  verb="orbit", status="accepted", detail="ok",
                                  ts_ms=h.clock.t))
    assert _hud_state(h) == "acked"
    h.advance(2_100)
    assert _hud_state(h) is None


def test_settled_card_shows_no_ack_when_a_later_step_fails():
    """R2-6: arm accepted (ACK) then takeoff rejected: the card must not keep showing ACK."""
    h = Harness(landed=(True, True))
    pid = h.open_card("drone1", "orbit")
    h.confirm()
    assert h.state(pid) == "dispatched"
    for i, (verb, st) in enumerate((("arm", "accepted"), ("takeoff", "rejected"))):
        h.core.on_execution(Execution(exec_id=f"x{i}", proposal_id=pid, asset_id="drone1",
                                      step_idx=0, verb=verb, status=st, detail="",
                                      ts_ms=h.clock.t))
        if verb == "arm":
            assert _hud_state(h) == "acked"
    assert _hud_state(h) == "no_ack"
    assert "D1 TASK FAILED" in h.toasts()


def test_settled_card_shows_no_ack_when_the_task_raises():
    h = Harness()
    pid = h.open_card()
    h.confirm()
    h.core.on_execution(Execution(exec_id="a", proposal_id=pid, asset_id="drone1", step_idx=0,
                                  verb="orbit", status="accepted", detail="", ts_ms=h.clock.t))
    t = h.core._tasks["drone1"]
    t.actions.append(("goto", 0, 50.0))

    def boom(*a, **k):
        raise RuntimeError("adapter bug")

    h.adapter.goto = boom
    h.advance(50)
    assert _hud_state(h) == "no_ack" and "D1 TASK FAILED" in h.toasts()


def test_card_no_ack_after_3s():
    h = Harness()
    h.open_card()
    h.confirm()
    h.advance(2_900)
    assert _hud_state(h) == "sent"
    h.advance(200)
    assert _hud_state(h) == "no_ack"


@pytest.mark.parametrize("how,want", [("timeout", "not_sent_timeout"), ("cancel", "cancelled")])
def test_card_settles_on_timeout_and_cancel(how, want):
    h = Harness()
    h.open_card()
    if how == "timeout":
        h.advance(10_000)
    else:
        h.press("cancel", verb="cancel")
    assert _hud_state(h) == want
    h.advance(2_100)
    assert _hud_state(h) is None


def test_new_card_and_stop_replace_a_settled_card():
    h = Harness()
    h.open_card()
    h.confirm()
    assert _hud_state(h) == "sent"
    h.tap("triple_tap", 3)
    assert _hud_state(h) is None
    h.open_card("drone2", "goto", shown=False)
    assert _hud_state(h) == "lockout"


# ------------------------------------------------------------------ R2-1 / L33
def _ev(kind, seq, **kw):
    from edith_common.models import InputEvent

    return InputEvent(kind=kind, gesture_seq=seq, pointer_count=1, **kw)


def test_triple_tap_stops_from_a_connected_non_active_session():
    """L33: s1 open, s2 open (active): s1's triple tap still stops; its other inputs do not
    reach the card."""
    h = Harness()
    h.core.on_glasses_connect("s1")
    h.core.on_glasses_connect("s2")
    pid = h.open_card()
    h.core.on_input(_ev("double_tap", 1), session_id="s1")      # cancel: active only
    h.advance(500)
    assert h.state(pid) == "await_confirm"
    h.core.on_input(_ev("triple_tap", 2), session_id="s1")
    assert len(stops(h)) == 1 and stops(h)[0].source == "temple"


def test_taps_count_per_session_and_never_sum_across_sessions():
    h = Harness()
    h.core.on_glasses_connect("s1")
    h.core.on_glasses_connect("s2")
    for sid in ("s1", "s1", "s2"):                               # same gesture_seq 5
        h.core.on_input(_ev("tap", 5), session_id=sid)
    assert stops(h) == []
    h.core.on_input(_ev("tap", 5), session_id="s1")              # s1's third tap
    assert len(stops(h)) == 1


def test_a_non_active_session_never_opens_a_press_or_confirms():
    from edith_common.models import VoiceSessionStart

    h = Harness()
    h.core.on_glasses_connect("s1")
    h.core.on_glasses_connect("s2")
    pid = h.open_card()
    h.core.on_input(_ev("ptt_down", 9, held_ms=300, ctx={"proposal_id": pid}), session_id="s1")
    assert h.core._open == {}
    h.core.on_input(_ev("two_finger_hold", 10, duration_ms=1500, ctx={"proposal_id": pid}),
                    session_id="s1")
    assert h.state(pid) == "await_confirm"
    # the active session's own press is untouched by s1
    h.core.on_input(_ev("ptt_down", 11, held_ms=300, ctx={"proposal_id": pid}), session_id="s2")
    h.core.on_voice_session(VoiceSessionStart(session_id="vs-2", trigger="ptt"))
    h.core.on_input(_ev("ptt_up", 9), session_id="s1")           # s1's release: ignored
    assert h.core._open["ptt"].end_recv_ms is None


def test_promoted_session_becomes_active_and_the_card_dies():
    h = Harness()
    h.core.on_glasses_connect("s1")
    h.core.on_glasses_connect("s2")
    pid = h.open_card()
    h.core.on_glasses_disconnect("s2")                            # active closes
    h.core.on_glasses_connect("s1")                               # the wiring promotes s1
    assert h.core.connected and h.core.active_session == "s1"
    assert h.state(pid) == "invalidated"                          # I4
    pid2 = h.open_card()
    h.confirm()
    assert h.state(pid2) == "dispatched"


# ------------------------------------------------------------------ C47 / glasses R2-8
def test_a_warning_toast_invalidates_the_live_card():
    """The glasses hide the card under a WARNING toast: a late HOLD FAILED invalidates the open
    card, and a confirm then does nothing."""
    h = Harness()
    ss = h.core.stop("all", "voice")
    pid = h.open_card()
    assert h.state(pid) == "await_confirm"
    h.core.on_execution(Execution(exec_id="h1", proposal_id=None, stop_id=ss.stop_id,
                                  asset_id="drone2", step_idx=0, verb="hold", status="failed",
                                  detail="no COMMAND_ACK for 176", ts_ms=h.clock.t))
    assert h.state(pid) == "invalidated"
    h.confirm()
    assert h.events("confirmation") == [] and h.adapter.motion() == []


def test_caution_toasts_leave_the_card():
    h = Harness()
    pid = h.open_card()
    h.core.toast("VOICE DOWN · USE TOUCH", "caution", 5_000)
    assert h.state(pid) == "await_confirm"
    h.core.toast("SAFETY FAULT · I1", "warning", 5_000)
    assert h.state(pid) == "invalidated"
