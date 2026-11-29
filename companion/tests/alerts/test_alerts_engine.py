"""D3c alert-engine acceptance tests (PLAN §5.3 D3c; C10, C47, C81, C100, C101, C109, I8)."""

from __future__ import annotations

from _h_alerts_util import T0, alert, shown, track
from edith_common.models import HudEvent
from edith_companion.alerts import AlertEngine, ranker


def _cur(eng, now):
    v = eng.view(now)
    return v.current.alert_id if v.current else None


# ---------------------------------------------------------------- ranking
def test_score_formula():
    a = alert("a", prox=1.0)
    s = a.signals
    expect = 0.35 + 0.15 * s.recency + 0.15 * s.novelty + 0.10 * s.class_w + 0.05 * s.conf
    assert abs(ranker.score(s) - expect) < 1e-9
    aoi = s.model_copy(update={"aoi": 1.0})
    assert abs(ranker.score(aoi) - expect - 0.1) < 1e-9


def test_dwell_3s_and_preempt_margin():
    eng = AlertEngine()
    eng.offer(alert("a", "t1", prox=0.0), T0, track("t1"))
    assert _cur(eng, T0) == "a"
    # +0.35 better, but only 1 s of dwell: queued
    eng.offer(alert("b", "t2", prox=1.0), T0 + 1000, track("t2", e=200))
    assert _cur(eng, T0 + 1000) == "a"
    eng.tick(T0 + 2999)
    assert _cur(eng, T0 + 2999) == "a"
    eng.tick(T0 + 3000)
    assert _cur(eng, T0 + 3000) == "b"
    assert eng.view(T0 + 3000).queue["caution"] == 1      # pre-empted, not dropped


def test_margin_below_0p2_never_preempts():
    eng = AlertEngine()
    eng.offer(alert("a", "t1", prox=0.0), T0, track("t1"))
    eng.offer(alert("b", "t2", prox=0.5), T0 + 100, track("t2", e=200))   # +0.175
    eng.tick(T0 + 30_000)
    assert _cur(eng, T0 + 30_000) == "a"


def test_tier_wins_outright():
    eng = AlertEngine()
    eng.offer(alert("a", "t1", prox=1.0), T0, track("t1"))
    eng.offer(alert("w", "t2", tier="warning", prox=0.0), T0 + 10, track("t2", e=200))
    assert _cur(eng, T0 + 10) == "w"


# ---------------------------------------------------------------- suppression
def _dismissed_engine():
    eng = AlertEngine()
    eng.offer(alert("a", "t1", rng=300.0), T0, track("t1"))
    shown(eng, T0)
    eff = eng.respond("dismiss", T0 + 100)
    assert [f.verb for f in eff.feedback] == ["dismiss"] and eff.feedback[0].alert_id == "a"
    return eng


def test_suppression_track_and_disc_10min():
    eng = _dismissed_engine()
    t = T0 + 60_000
    assert eng.offer(alert("a2", "t1"), t, track("t1")).suppressed
    assert eng.offer(alert("n1", "t9"), t, track("t9", e=10.0)).suppressed     # 10 m disc
    assert not eng.offer(alert("n2", "t8", rng=310), t,
                         track("t8", e=10.0, cls="person")).suppressed       # other class
    assert not eng.offer(alert("n3", "t7"), t, track("t7", e=25.0)).suppressed  # outside 15 m
    assert eng.suppressed(track("t6", e=5.0), t)                            # CoT gate (C99)
    late = T0 + 100 + 600_000
    assert not eng.offer(alert("a3", "t1"), late, track("t1")).suppressed


def test_suppression_overrides_escalation_and_closure():
    eng = _dismissed_engine()
    t = T0 + 60_000
    assert not eng.offer(alert("w", "t1", tier="warning"), t, track("t1")).suppressed
    eng2 = _dismissed_engine()
    assert eng2.offer(alert("c1", "t1", rng=220.0), t, track("t1")).suppressed  # 27% closer
    assert not eng2.offer(alert("c2", "t1", rng=210.0), t, track("t1")).suppressed  # 30%


def test_friend_associated_never_alerted_i8():
    eng = AlertEngine()
    eff = eng.offer(alert("a", "t1"), T0, track("t1", cls="person", assoc_friend_uid="tm-2"))
    assert eff.noop and eng.view(T0).current is None and eng.view(T0).queue_count == 0


# ---------------------------------------------------------------- flood
def test_flood_collapse_more_than_3_in_10s():
    eng = AlertEngine()
    for i in range(4):
        eng.offer(alert(f"a{i}", f"t{i}"), T0 + i * 2000, track(f"t{i}", e=i * 50.0))
    v = eng.view(T0 + 6000)
    assert v.is_flood and v.current.label == "4 NEW" and v.queue_count == 0
    assert v.current.bearing_deg is None
    eng.offer(alert("a4", "t4"), T0 + 8000, track("t4", e=400))
    assert eng.view(T0 + 8000).current.label == "5 NEW"


def test_no_flood_for_3_or_spread_out():
    eng = AlertEngine()
    for i in range(3):
        eng.offer(alert(f"a{i}", f"t{i}"), T0 + i * 1000, track(f"t{i}", e=i * 50.0))
    assert not eng.view(T0 + 3000).is_flood
    eng2 = AlertEngine()
    for i in range(4):
        eng2.offer(alert(f"a{i}", f"t{i}"), T0 + i * 4000, track(f"t{i}", e=i * 50.0))
    assert not eng2.view(T0 + 12_000).is_flood


def test_flood_dismiss_all_and_details_expand():
    eng = AlertEngine()
    for i in range(4):
        eng.offer(alert(f"a{i}", f"t{i}"), T0 + i, track(f"t{i}", e=i * 50.0))
    shown(eng, T0 + 10)
    assert eng.respond("watch", T0 + 20).noop          # watch on a flood → SAY DETAILS
    eff = eng.respond("details", T0 + 30)
    assert not eff.noop and eng.view(T0 + 30).queue_count + 1 == 4
    eng2 = AlertEngine()
    for i in range(4):
        eng2.offer(alert(f"a{i}", f"t{i}"), T0 + i, track(f"t{i}", e=i * 50.0))
    shown(eng2, T0 + 10)
    eff = eng2.respond("dismiss", T0 + 20)
    assert sorted(f.track_id for f in eff.feedback) == ["t0", "t1", "t2", "t3"]


# ---------------------------------------------------------------- budget (C81, C100)
def test_over_budget_caution_queues_never_dropped():
    eng = AlertEngine()
    for i, t in enumerate((T0, T0 + 20_000)):
        eng.offer(alert(f"a{i}", f"t{i}"), t, track(f"t{i}", e=i * 100.0))
        shown(eng, t)
        eng.respond("mark", t + 100)
    eng.offer(alert("c", "t5"), T0 + 30_000, track("t5", e=500))
    v = eng.view(T0 + 30_000)
    assert v.current is None and v.queue["caution"] == 1        # held, not dropped
    b = eng.budget(T0 + 30_000)
    assert b.shown_60s == 2 and b.held_over_budget == 1
    eng.tick(T0 + 59_999)
    assert _cur(eng, T0 + 59_999) is None
    eng.tick(T0 + 60_000)
    assert _cur(eng, T0 + 60_000) == "c"
    assert eng.budget(T0 + 60_000).shown_total == 3


def test_warning_bypasses_budget():
    eng = AlertEngine()
    for i, t in enumerate((T0, T0 + 1000)):
        eng.offer(alert(f"a{i}", f"t{i}"), t, track(f"t{i}", e=i * 100.0))
        shown(eng, t)
        eng.respond("mark", t + 100)
    eng.offer(alert("w", "t5", tier="warning"), T0 + 2000, track("t5", e=500))
    assert _cur(eng, T0 + 2000) == "w"


# ---------------------------------------------------------------- card open (C81, C101)
def test_card_open_caution_queues_warning_invalidates():
    eng = AlertEngine()
    eng.offer(alert("a", "t1"), T0, track("t1"))
    eng.set_card_open(True, T0 + 100)
    eff = eng.offer(alert("b", "t2", prox=1.0), T0 + 5000, track("t2", e=100))
    assert not eff.invalidate_card
    v = eng.view(T0 + 5000)
    assert v.current.alert_id == "a" and v.queue["caution"] == 1        # +1
    eff = eng.offer(alert("w", "t3", tier="warning"), T0 + 6000, track("t3", e=200))
    assert eff.invalidate_card and _cur(eng, T0 + 6000) == "w"
    assert not eng.card_open


def test_card_open_bare_dismiss_noop_alert_not_suppressed():
    eng = AlertEngine()
    eng.offer(alert("a", "t1"), T0, track("t1"))
    shown(eng, T0)
    eng.on_hud_event(HudEvent(kind="card_shown", ref="p1", ts_ms=T0 + 100), T0 + 100)
    eng.on_hud_event(HudEvent(kind="alert_cleared", ref="a", ts_ms=T0 + 100), T0 + 100)
    eff = eng.respond("dismiss", T0 + 500)
    assert eff.noop and eff.toast == "NO ALERT" and eff.feedback == []
    assert not eng.suppressed(track("t1"), T0 + 500)
    eng.on_hud_event(HudEvent(kind="card_cleared", ref="p1", ts_ms=T0 + 900), T0 + 900)
    assert _cur(eng, T0 + 900) == "a"


# ---------------------------------------------------------------- bare-response scoping
def test_bare_watch_no_alert_noop():
    eng = AlertEngine()
    eff = eng.respond("watch", T0)
    assert eff.noop and eff.toast == "NO ALERT" and eff.feedback == []
    assert eng.view(T0).toast[0] == "NO ALERT"
    eng.offer(alert("a", "t1"), T0 + 10, track("t1"))       # not yet acknowledged as shown
    assert eng.respond("watch", T0 + 20).noop


def test_mark_3s_after_watch_applies_to_watched():
    eng = AlertEngine()
    eng.offer(alert("a", "t1"), T0, track("t1"))
    shown(eng, T0)
    eff = eng.respond("watch", T0 + 500)
    assert [(f.verb, f.alert_id) for f in eff.feedback] == [("watch", "a")]
    assert eng.view(T0 + 500).pinned.alert_id == "a"
    eng.on_hud_event(HudEvent(kind="alert_cleared", ref="a", ts_ms=T0 + 600), T0 + 600)
    eff = eng.respond("mark", T0 + 3500)
    assert [(f.verb, f.alert_id, f.track_id) for f in eff.feedback] == [("mark", "a", "t1")]


# ---------------------------------------------------------------- gesture dismiss (C47)
def test_warning_gesture_dismiss_refused():
    eng = AlertEngine()
    eng.offer(alert("w", "t1", tier="warning"), T0, track("t1"))
    shown(eng, T0)
    assert eng.view(T0).current.gesture_dismiss is False
    eff = eng.gesture_dismiss(T0 + 100)
    assert eff.noop and eff.reason == "gesture_dismiss_false" and _cur(eng, T0 + 100) == "w"


def test_gesture_dismiss_undo_and_slide_back():
    eng = AlertEngine()
    eng.offer(alert("a", "t1"), T0, track("t1"))
    shown(eng, T0)
    eff = eng.gesture_dismiss(T0 + 100)
    assert eff.feedback == [] and eff.toast == "DISMISSED · slide back to undo"
    v = eng.view(T0 + 100)
    assert v.undo == ("a", T0 + 3100) and v.current is None
    eff = eng.slide_back(T0 + 2000)
    assert eff.feedback == [] and _cur(eng, T0 + 2000) == "a"
    assert eng.tick(T0 + 4000).feedback == []                 # nothing commits after undo
    shown(eng, T0 + 4000)
    eng.gesture_dismiss(T0 + 5000)
    assert eng.tick(T0 + 7999).feedback == []
    eff = eng.tick(T0 + 8000)
    assert [(f.verb, f.method) for f in eff.feedback] == [("dismiss", "gesture")]
    assert eng.slide_back(T0 + 8100).noop
    assert eng.suppressed(track("t1"), T0 + 8100)


# ---------------------------------------------------------------- review round 1 (PER-3/5/7)
def test_ttl_runs_from_first_display_after_a_long_queue():
    """PER-5: an alert queued 610 s behind a card is shown, not retired 0.5 s later."""
    eng = AlertEngine()
    eng.set_card_open(True, T0)
    eng.offer(alert("q", "tq"), T0, track("tq"))
    assert eng.set_card_open(False, T0 + 610_000).shown == "q"
    eng.tick(T0 + 610_500)
    assert _cur(eng, T0 + 610_500) == "q"
    eng.tick(T0 + 610_000 + 600_001)
    assert _cur(eng, T0 + 1_300_000) is None


def test_reoffer_updates_in_place_keeping_id_and_ttl_and_moves_the_disc():
    """PER-7: re-offers keep the alert (same id, created/expiry) but move the dismiss disc and
    the closure reference to where the track is when the operator dismisses it."""
    eng = AlertEngine()
    eff = eng.offer(alert("a", "t1", rng=300.0), T0, track("t1", n=300.0))
    assert eff.created and eff.alert_id == "a"
    shown(eng, T0)
    eff = eng.offer(alert("b", "t1", rng=200.0, now=T0 + 5_000), T0 + 5_000,
                    track("t1", n=200.0))
    assert not eff.created and eff.alert_id == "a"
    v = eng.view(T0 + 5_000).current
    assert (v.alert_id, v.range_m, v.created_ms) == ("a", 200.0, T0)
    eng.respond("dismiss", T0 + 6_000)
    t = T0 + 7_000
    assert eng.suppressed(track("t9", n=205.0), t)           # disc at the dismiss-time position
    assert not eng.suppressed(track("t9", n=290.0), t)       # not where it was first offered
    assert eng.offer(alert("c", "t1", rng=150.0), t, track("t1", n=150.0)).suppressed  # 25 %
    assert eng.has(alert("x", "t1").ref) is False


def test_escalation_in_place_flashes_and_invalidates_the_card():
    """PER-3: a CAUTION contact that closes inside 150 m becomes the WARNING (same alert id);
    it invalidates an open card even though it was already on the banner."""
    eng = AlertEngine()
    eng.offer(alert("a", "t1"), T0, track("t1"))
    shown(eng, T0)
    eng.set_card_open(True, T0 + 1_000)
    eff = eng.offer(alert("z", "t1", tier="warning", rng=120.0), T0 + 2_000,
                    track("t1", n=120.0))
    v = eng.view(T0 + 2_000)
    assert (v.current.alert_id, v.current.tier) == ("a", "warning")
    assert eff.invalidate_card and not v.card_open and not eff.created
    assert v.flash_until_ms == T0 + 2_000 + 2_000


def test_escalated_flood_member_stands_on_its_own():
    eng = AlertEngine()
    for i in range(4):
        eng.offer(alert(f"a{i}", f"t{i}", now=T0 + i), T0 + i, track(f"t{i}", e=40.0 * i))
    assert eng.view(T0 + 10).is_flood
    eng.offer(alert("w", "t2", tier="warning", rng=100.0), T0 + 20, track("t2", n=100.0))
    v = eng.view(T0 + 20)
    assert (v.current.alert_id, v.current.tier, v.is_flood) == ("a2", "warning", False)
    assert v.queue["caution"] == 1
