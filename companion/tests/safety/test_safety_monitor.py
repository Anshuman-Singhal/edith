"""D3b: the runtime InvariantMonitor flags each invariant's violation (and is quiet when clean)."""

from __future__ import annotations

from _c_safety import Harness
from edith_companion.safety import InvariantMonitor
from edith_companion.safety.testing import make_alert, make_track


def tr(pid, frm, to, aid="drone1"):
    return ("proposal.transition", {"proposal_id": pid, "asset_id": aid, "from": frm, "to": to})


def feed(m, evs):
    for k, b in evs:
        m.feed(k, b)
    return m.ids()


def mot(aid="drone1", pid=None, cls="MOTION"):
    return ("outbound", {"asset_id": aid, "cls": cls, "msg": "goto", "proposal_id": pid})


def test_clean_run_has_no_violations():
    h = Harness()
    h.open_card()
    h.confirm()
    h.core.stop("all")
    h.open_card("drone2", "orbit")
    h.confirm()
    assert h.monitor.violations == [] and len(h.adapter.motion()) == 2


def test_I1_motion_without_confirmation():
    m = InvariantMonitor()
    assert "I1" in feed(m, [tr("p", None, "proposed"), mot(pid="p")])


def test_I1_motion_with_lockout_confirmation():
    m = InvariantMonitor()
    evs = [tr("p", None, "proposed"),
           ("proposal", {"proposal_id": "p", "state": "proposed", "card_shown_ms": 1000,
                         "lockout_until_ms": 1600}),
           tr("p", "proposed", "await_confirm"),
           ("confirmation", {"proposal_id": "p", "method": "ptt",
                             "press": {"est_start_ms": 1200}, "asr": {"text_norm": "confirm"}}),
           tr("p", "await_confirm", "confirmed"), tr("p", "confirmed", "dispatched"),
           mot(pid="p")]
    assert feed(m, evs) == {"I1"}


def test_I2_unconfirmed_and_unclassified():
    m = InvariantMonitor()
    assert feed(m, [mot(pid=None), mot(cls="WEIRD")]) == {"I2"}
    assert feed(InvariantMonitor(), [mot(cls="SAFE"), mot(cls="CONFIG")]) == set()


def test_I3_two_live():
    m = InvariantMonitor()
    assert "I3" in feed(m, [tr("a", None, "proposed"), tr("b", None, "proposed")])


def test_I4_live_across_disconnect():
    m = InvariantMonitor()
    assert "I4" in feed(m, [tr("a", None, "proposed"), ("glasses", {"state": "disconnected"})])


def test_I5_illegal_or_inconsistent():
    m = InvariantMonitor()
    assert "I5" in feed(m, [tr("a", None, "proposed"), tr("a", "proposed", "dispatched")])
    m = InvariantMonitor()
    assert "I5" in feed(m, [tr("a", None, "proposed"), tr("a", "await_confirm", "cancelled")])


def test_I6_I8_tracks():
    m = InvariantMonitor()
    t = make_track("t1").model_dump()
    t["affiliation"] = "hostile"
    assert "I6" in feed(m, [("track", t)])
    m = InvariantMonitor()
    assert feed(m, [("track", make_track("t2", assoc="tm-2")),
                    ("alert", make_alert("al", "t2")), ("cot", {"track_id": "t2"})]) == {"I8"}
    assert len(m.violations) == 2


def test_I7_motion_after_stop_from_older_confirm():
    h = Harness()
    h.open_card()
    h.confirm()
    pid = h.adapter.motion()[0]["proposal_id"]
    h.core.stop("all")
    h.monitor.feed(*mot(pid=pid))                    # e.g. a retry the adapter failed to cancel
    assert "I7" in h.monitor.ids()


def test_on_violation_callback():
    seen = []
    m = InvariantMonitor(on_violation=lambda i, d: seen.append(i))
    m.feed(*mot(pid=None))
    assert seen == ["I2"]
