"""D3b: confirm rule — press-outcome table (voice §5), Rejected and Accepted bullets."""

from __future__ import annotations

import pytest
from _c_safety import Harness

from edith_companion.safety import confirm_rule as cr


def dispatched(h, pid):
    return h.state(pid) == "dispatched" and any(c["proposal_id"] == pid
                                                 for c in h.adapter.motion())


def no_motion(h):
    return h.adapter.motion() == []


# ------------------------------------------------------------------ pure rule
@pytest.mark.parametrize("t", ["confirm", "Confirm.", " CONFIRM! ", "confirm?", "Confirm;"])
def test_rule_text_positive(t):
    assert cr.is_confirm_text(t)


@pytest.mark.parametrize("t", ["confirmed", "confirm it", "yes", "okay", "roger", "conform",
                               "confirm confirm", "and then you confirm it. Confirm.", "",
                               "cоnfirm", "confirm-", "'confirm'"])
def test_rule_text_negative(t):
    assert not cr.is_confirm_text(t)


def test_est_start():
    assert cr.est_start_ms(10_000, 300, 40) == 9_680


# ------------------------------------------------------------------ press-outcome rows
def test_row_confirm_dispatches():
    h = Harness()
    pid = h.open_card()
    assert h.state(pid) == "await_confirm" and no_motion(h)
    h.confirm()
    assert dispatched(h, pid)
    assert h.events("confirmation")[0].asr.text_norm == "confirm"
    assert not h.monitor.violations


@pytest.mark.parametrize("how", ["lockout", "wrong_ctx", "no_ctx"])
def test_row_confirm_gated_no_change(how):
    h = Harness()
    pid = h.open_card(shown=False)
    h.card_shown(pid)
    if how == "lockout":
        h.advance(500)
        h.confirm()
    else:
        h.advance(1000)
        h.confirm(ctx="other-proposal" if how == "wrong_ctx" else None)
    h.advance(100)
    assert h.state(pid) == "await_confirm" and no_motion(h)


def test_row_cancel_not_gated_by_lockout():
    h = Harness()
    pid = h.open_card(shown=False)
    h.card_shown(pid)
    h.advance(200)                                  # inside lockout, no ctx
    h.press("cancel", verb="cancel", ctx=None)
    assert h.state(pid) == "cancelled" and no_motion(h)


def test_row_stop_not_gated_by_lockout():
    h = Harness()
    pid = h.open_card(shown=False)
    h.card_shown(pid)
    h.advance(100)
    h.press("abort", kind="safety_stop", ctx=None)
    assert h.state(pid) == "superseded"
    assert len(h.events("safety_stop")) == 1
    assert [c["op"] for c in h.adapter.calls if c["op"] == "hold"] == ["hold", "hold"]
    assert no_motion(h)


def test_row_new_command_supersedes():
    h = Harness()
    pid = h.open_card()
    h.command("drone2", "goto")
    new = h.live
    assert h.state(pid) == "superseded" and new is not None and new.id != pid
    assert new.f["asset_id"] == "drone2" and no_motion(h)


def test_row_new_command_from_lockout_press_no_change():
    h = Harness()
    pid = h.open_card(shown=False)
    h.card_shown(pid)
    h.advance(400)
    h.command("drone2", "goto")                     # est_start = +100 < +600
    assert h.live.id == pid and h.state(pid) == "proposed"


def test_row_say_again_rerenders_expiry_unchanged():
    h = Harness()
    pid = h.open_card()
    exp = h.live.f["expires_ms"]
    h.press("say again", verb="say_again")
    assert h.events("card.rerender") == [{"proposal_id": pid}]
    assert h.live.id == pid and h.live.f["expires_ms"] == exp


def test_row_hud_cmd_applied_card_kept():
    h = Harness()
    pid = h.open_card()
    h.press("night mode", kind="hud", verb="night_mode")
    assert len(h.events("hud_cmd")) == 1 and h.live.id == pid


@pytest.mark.parametrize("w", ["watch", "mark", "dismiss", "details"])
def test_row_bare_response_noop_no_alert(w):
    h = Harness()
    h.show_alert()
    pid = h.open_card()
    h.press(w, verb=w)
    assert h.events("feedback") == [] and "NO ALERT" in h.toasts() and h.live.id == pid


@pytest.mark.parametrize("t", ["", "uh drone", "mumble mumble"])
def test_row_empty_or_unparsed_no_change(t):
    h = Harness()
    pid = h.open_card()
    h.press(t, kind="command", result="say_again")
    assert h.live.id == pid and h.state(pid) == "await_confirm" and no_motion(h)


def test_card_over_alert_bare_dismiss():
    """Card open over alert A + bare `dismiss` → 0 Feedback, A not suppressed."""
    h = Harness()
    h.show_alert("al-A")
    pid = h.open_card()
    h.hud("alert_cleared", "al-A")                  # the card covers the banner (C101)
    h.press("dismiss", verb="dismiss")
    h.press("watch", verb="watch")                  # even WATCH does not pin it
    assert h.events("feedback") == []
    # without the glasses' alert_cleared it is still NOOP
    h.hud("alert_shown", "al-A")
    h.press("dismiss", verb="dismiss")
    assert h.events("feedback") == []
    h.press("cancel", verb="cancel")
    assert h.state(pid) == "cancelled"
    h.hud("alert_shown", "al-A")                    # card closed: A comes back, still live
    h.press("dismiss", verb="dismiss")
    fb = h.events("feedback")
    assert len(fb) == 1 and fb[0].alert_id == "al-A" and fb[0].verb == "dismiss"


def test_bare_mark_after_watch_uses_pinned():
    h = Harness()
    h.show_alert("al-A")
    h.press("watch", verb="watch")
    h.hud("alert_cleared", "al-A")
    h.press("mark", verb="mark")
    assert [f.verb for f in h.events("feedback")] == ["watch", "mark"]


# ------------------------------------------------------------------ Rejected bullets
def test_reject_confirm_without_card_shown():
    h = Harness()
    pid = h.open_card(shown=False)
    h.advance(2000)
    h.confirm()
    assert h.state(pid) == "proposed" and no_motion(h)


def test_reject_press_started_in_lockout_by_held_estimate():
    h = Harness()
    pid = h.open_card(shown=False)
    h.card_shown(pid)
    h.advance(700)                                  # received after lockout ...
    h.confirm(held_ms=300)                          # ... but started at +400 ms
    assert h.state(pid) == "await_confirm" and no_motion(h)
    assert h.events("confirm.rejected")[-1]["rule"] == 3


def test_reject_rtt_counts_in_estimate():
    h = Harness()
    h.core.on_rtt(400)
    pid = h.open_card(shown=False)
    h.card_shown(pid)
    h.advance(1000)
    h.confirm(held_ms=300)                          # est = +1000-300-200 = +500
    assert h.state(pid) == "await_confirm"


def test_reject_ctx_mismatch():
    h = Harness()
    pid = h.open_card()
    h.confirm(ctx="prop-stale")
    assert h.state(pid) == "await_confirm" and h.events("confirm.rejected")[-1]["rule"] == 4


def test_reject_confirmed():
    h = Harness()
    pid = h.open_card()
    h.press("confirmed", verb="confirm")
    assert h.state(pid) == "await_confirm" and no_motion(h)


def test_reject_ptt_up_after_expiry():
    h = Harness()
    pid = h.open_card()                             # now = card_shown + 1000
    h.confirm(hold_ms=9_500)                        # up at +10.5 s
    assert h.state(pid) == "expired" and no_motion(h)
    assert "NOT SENT — timed out" in h.toasts()


def test_accept_final_inside_grace_after_in_time_up():
    h = Harness()
    pid = h.open_card()
    h.confirm(hold_ms=8_500, final_ms=1_200)        # up at +9.5 s, final at +10.7 s
    assert dispatched(h, pid)


def test_reject_final_after_grace():
    h = Harness()
    pid = h.open_card()
    h.confirm(final_ms=1_600)
    assert h.state(pid) != "dispatched" and no_motion(h)


def test_reject_two_finger_900():
    h = Harness(temple_enabled=True)
    pid = h.open_card()
    h.two_finger(900)
    assert h.state(pid) == "await_confirm" and no_motion(h)


def test_accept_two_finger_1000_when_enabled():
    h = Harness(temple_enabled=True)
    pid = h.open_card(shown=False)
    h.card_shown(pid)
    h.advance(1700)
    h.two_finger(1000)                              # started +700
    assert dispatched(h, pid)


def test_reject_two_finger_started_before_card_shown():
    h = Harness(temple_enabled=True)
    pid = h.open_card(shown=False)
    h.card_shown(pid)
    h.advance(900)
    h.two_finger(1200)                              # started 300 ms before card_shown
    assert h.state(pid) == "await_confirm" and no_motion(h)
    assert h.events("confirm.rejected")[-1]["rule"] == 3


def test_reject_two_finger_no_ctx():
    h = Harness(temple_enabled=True)
    pid = h.open_card()
    h.advance(2000)
    h.two_finger(1500, ctx=None)
    assert h.state(pid) == "await_confirm" and h.events("confirm.rejected")[-1]["rule"] == 4


def test_reject_temple_confirm_disabled():
    h = Harness(temple_enabled=False)
    pid = h.open_card()
    assert "touch_temple" not in h.live.f["confirm_with"]
    h.advance(2000)
    h.two_finger(1500)
    assert h.state(pid) == "await_confirm" and no_motion(h)


def test_reject_voice_text_outside_ptt_window():
    from edith_common.models import VoiceText

    h = Harness()
    pid = h.open_card()
    sid = h.press("", method="text", lines=[], intent_text="")   # press over, nothing said
    h.core.on_voice_text(VoiceText(session_id=sid, text="confirm"))
    h.core.on_voice_text(VoiceText(session_id="vs-never", text="confirm"))
    from edith_companion.safety.testing import make_intent
    h.core.on_intent(make_intent("confirm", session_id=sid, verb="confirm"))
    h.core.on_intent(make_intent("confirm", session_id="vs-never", verb="confirm"))
    assert h.state(pid) == "await_confirm" and no_motion(h)
    assert len(h.events("voice.ignored")) >= 2


def test_reject_joined_session_text_multiline():
    h = Harness()
    pid = h.open_card()
    h.press("Confirm.", lines=["And then you confirm it.", "Confirm."],
            intent_text="and then you confirm it. Confirm.")
    assert h.state(pid) == "await_confirm" and no_motion(h)
    h.press("Confirm.", lines=["And then you confirm it.", "Confirm."], intent_text="Confirm.")
    assert h.state(pid) == "await_confirm" and no_motion(h)


def test_reject_after_glasses_reconnect():
    h = Harness()
    pid = h.open_card()
    h.core.on_glasses_disconnect()
    h.core.on_glasses_connect()
    h.card_shown(pid)
    h.confirm(ctx=pid)
    assert h.state(pid) == "invalidated" and no_motion(h)
    assert not h.monitor.violations


# ------------------------------------------------------------------ Accepted bullets
def test_accept_bt_ptt():
    h = Harness()
    pid = h.open_card()
    h.confirm(method="bt_ptt")
    assert dispatched(h, pid) and h.events("confirmation")[0].method == "bt_ptt"


def test_accept_text_say():
    h = Harness()
    pid = h.open_card()
    h.confirm(method="text")
    assert dispatched(h, pid) and h.events("confirmation")[0].method == "text"


def test_reject_touch_companion_bad_nonce_or_short():
    h = Harness()
    pid = h.open_card()
    n = h.live.f["nonce"]
    assert not h.core.on_touch_companion(pid, "bad", h.clock.t - 1200, h.clock.t)
    assert not h.core.on_touch_companion(pid, n, h.clock.t - 900, h.clock.t)
    assert h.state(pid) == "await_confirm" and no_motion(h)


def test_touch_companion_valid_hold():
    h = Harness()
    pid = h.open_card()
    n = h.live.f["nonce"]
    down = h.clock.t
    h.advance(1100)
    assert h.core.on_touch_companion(pid, n, down) and dispatched(h, pid)


@pytest.mark.parametrize("word,kind,end", [("abort", "safety_stop", "superseded"),
                                           ("cancel", "response", "cancelled")])
def test_accept_abort_cancel_in_lockout_press(word, kind, end):
    h = Harness()
    pid = h.open_card(shown=False)
    h.card_shown(pid)
    h.advance(300)                                  # press started in lockout
    h.press(word, kind=kind, verb=None if kind == "safety_stop" else "cancel")
    assert h.state(pid) == end and no_motion(h)


def test_confirm_parked_until_ptt_up():
    h = Harness()
    pid = h.open_card()
    h.confirm(end=False)                            # final arrives before ptt_up
    assert h.state(pid) == "await_confirm" and no_motion(h)
    from edith_common.models import InputEvent
    h.core.on_input(InputEvent(kind="ptt_up", gesture_seq=999, pointer_count=1))
    assert dispatched(h, pid)
