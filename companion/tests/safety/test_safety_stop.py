"""D3b: safety stop, gestures, dispatch rules (mission upload, RTL/land, lost asset)."""

from __future__ import annotations

import time

import pytest
from _c_safety import Harness

from edith_companion.safety.testing import make_teammate


def holds(h):
    return [c for c in h.adapter.calls if c["op"] == "hold"]


def test_stop_immediate_supersedes_pending():
    h = Harness()
    pid = h.open_card()
    t0 = h.clock.t
    w0 = time.perf_counter()
    h.press("all stop", kind="safety_stop", asset_ref="all")
    wall_ms = (time.perf_counter() - w0) * 1000
    assert h.state(pid) == "superseded"
    assert {c["asset_id"] for c in holds(h)} == {"drone1", "drone2"}
    assert all(c["t"] - t0 <= 500 for c in holds(h)) and wall_ms < 500
    assert "ALL HOLD" in h.toasts() and h.adapter.motion() == []


def test_callsign_stop_scoped():
    h = Harness()
    h.press("drone two hold position", kind="safety_stop", asset_ref="drone 2")
    assert [c["asset_id"] for c in holds(h)] == ["drone2"]
    assert "D2 HOLD" in h.toasts()


def test_spotting_stop_source():
    h = Harness()
    h.press("drone two orbit ... abort", kind="safety_stop", asset_ref="2", stop_via="spotting")
    assert h.events("safety_stop")[0].source == "voice_spotting"


def test_stop_cancels_follow_loop_before_hold():
    h = Harness()
    h.world.teammates["tm-2"] = make_teammate("tm-2", ts_ms=h.clock.t)
    pid = h.open_card("drone1", "follow", follow_uid="tm-2")
    h.confirm()
    assert h.state(pid) == "dispatched"
    h.advance(1000)
    h.advance(1000)
    assert h.adapter.ops("drone1").count("follow_reissue") == 2
    h.tap("triple_tap", 7)
    ops = h.adapter.ops("drone1")
    i_cancel, i_hold = ops.index("cancel_tasks"), ops.index("hold")
    assert i_cancel < i_hold
    assert "follow:" + pid in h.events("safety_stop")[0].cancelled_tasks
    n = len(h.adapter.calls)
    for _ in range(5):
        h.advance(1000)
    assert [c for c in h.adapter.calls[n:] if c["cls"] == "MOTION"] == []
    assert not h.core.authorize_motion("drone1", pid)
    assert not h.monitor.violations


def test_stop_cancels_pending_composed_steps():
    h = Harness(landed=(True, False), instant=False)
    pid = h.open_card("drone1", "orbit")
    h.confirm()
    assert h.adapter.ops("drone1") == ["arm", "takeoff"]   # waits for altitude
    h.world.update_asset("drone1", armed=True)
    h.press("abort", kind="safety_stop")
    h.world.update_asset("drone1", landed=False, alt_agl_m=60.0)
    h.advance(1000)
    assert "orbit" not in h.adapter.ops("drone1")
    assert pid in h.events("safety_stop")[0].cancelled_tasks


def test_double_then_triple_tap_stop_only():
    h = Harness()
    h.show_alert("al-A")
    h.tap("double_tap", 5)
    h.advance(250)
    h.tap("triple_tap", 5)
    for _ in range(6):
        h.advance(1000)
    assert len(h.events("safety_stop")) == 1 and h.events("feedback") == []
    assert h.events("undo") == []


def test_double_tap_alone_dismisses_after_hold_and_undo():
    h = Harness()
    h.show_alert("al-A")
    h.tap("double_tap", 5)
    h.advance(399)
    assert h.events("undo") == []
    h.advance(1)
    assert len(h.events("undo")) == 1 and h.events("feedback") == []
    h.advance(3000)
    assert [f.verb for f in h.events("feedback")] == ["dismiss"]
    assert h.events("feedback")[0].method == "gesture"


def test_double_tap_undo_and_warning():
    h = Harness()
    h.show_alert("al-A")
    h.tap("double_tap", 5)
    h.advance(500)
    h.core.on_input(__import__("edith_common.models", fromlist=["InputEvent"]).InputEvent(
        kind="slide_back", gesture_seq=6, pointer_count=1))
    h.advance(4000)
    assert h.events("feedback") == []
    h.show_alert("al-W", tier="warning")            # never gesture-dismissed (C47)
    h.tap("double_tap", 8)
    h.advance(5000)
    assert h.events("feedback") == []


def test_double_tap_cancels_card():
    h = Harness()
    pid = h.open_card()
    h.tap("double_tap", 3)
    h.advance(400)
    assert h.state(pid) == "cancelled"


@pytest.mark.parametrize("seq", [
    [("tap", 0), ("double_tap", 300), ("triple_tap", 600)],
    [("tap", 0), ("tap", 300), ("tap", 600)],
    [("double_tap", 0), ("tap", 300)],
])
def test_three_taps_in_600ms_stop_only(seq):
    h = Harness()
    h.show_alert("al-A")
    t = 0
    for kind, at in seq:
        h.advance(at - t)
        t = at
        h.tap(kind, 11)
    h.advance(5000)
    assert len(h.events("safety_stop")) == 1 and h.events("feedback") == []


def test_mission_upload_only_after_confirmation():
    h = Harness(landed=(True, False))
    pid = h.open_card("drone1", "search")
    h.advance(3000)
    assert h.adapter.calls == []
    h.confirm()
    ops = h.adapter.ops("drone1")
    assert ops == ["upload_mission", "arm", "start_mission"]
    up = h.adapter.calls[0]
    assert up["args"]["takeoff"] is True and up["proposal_id"] == pid
    ci = next(i for i, (k, _) in enumerate(h.log) if k == "confirmation")
    ui = next(i for i, (k, p) in enumerate(h.log)
              if k == "outbound" and p["msg"] == "upload_mission")
    assert ci < ui and not h.monitor.violations


def test_hold_for_lost_asset_not_sent_toast():
    h = Harness()
    h.world.update_asset("drone2", link="lost")
    h.press("all stop", kind="safety_stop")
    ss = h.events("safety_stop")[0]
    assert [c["asset_id"] for c in holds(h)] == ["drone1"]
    assert [n.asset_id for n in ss.not_sent] == ["drone2"]
    assert "D2 HOLD NOT SENT · LINK" in h.toasts()
    h.world.update_asset("drone2", link="ok")
    h.advance(5000)
    assert len(holds(h)) == 1                       # never queued


@pytest.mark.parametrize("verb", ["rtl", "land"])
def test_rtl_land_need_confirm(verb):
    h = Harness()
    pid = h.open_card("drone2", verb)
    h.advance(5000)
    assert h.adapter.motion() == []
    h.confirm()
    assert h.adapter.ops("drone2") == [verb] and h.state(pid) == "dispatched"


@pytest.mark.parametrize("verb", ["rtl", "land"])
def test_rtl_land_expire_without_confirm(verb):
    h = Harness()
    pid = h.open_card("drone2", verb)
    h.advance(10_000)
    assert h.state(pid) == "expired" and h.adapter.motion() == []


def test_composed_takeoff_then_orbit_after_altitude():
    h = Harness(landed=(True, False))
    h.open_card("drone1", "orbit")
    h.confirm()
    assert h.adapter.ops("drone1") == ["arm", "takeoff", "orbit"]


def test_gate_rejects_and_invalidates():
    h = Harness()
    h.world.update_asset("drone1", battery_pct=20.0)
    h.command("drone1", "orbit", ctx=None)
    assert h.live is None and any("BATT" in t for t in h.toasts())
    h.world.update_asset("drone1", battery_pct=80.0)
    pid = h.open_card("drone1", "orbit")
    h.world.update_asset("drone1", battery_pct=10.0)
    h.confirm()                                     # gate re-check fails (rule 7)
    assert h.state(pid) == "invalidated" and h.adapter.motion() == []


def test_link_lost_and_warning_invalidate():
    h = Harness()
    pid = h.open_card("drone2", "goto")
    h.world.update_asset("drone2", link="lost")
    h.advance(10)
    assert h.state(pid) == "invalidated"
    h.world.update_asset("drone2", link="ok")
    pid = h.open_card("drone2", "goto")
    h.core.on_warning("al-W")
    assert h.state(pid) == "invalidated"


def test_observe_contact_frozen_at_confirm():
    from edith_companion.safety.testing import make_track
    h = Harness()
    h.world.tracks["trk-3"] = make_track("trk-3", last_seen_ms=h.clock.t)
    pid = h.open_card("drone2", "observe", track_id="trk-3")
    h.world.tracks["trk-3"] = make_track("trk-3", last_seen_ms=h.clock.t, lat=40.0712)
    h.confirm()
    orb = [c for c in h.adapter.calls if c["op"] == "orbit"][0]
    assert orb["args"]["lat"] == 40.0712
    assert h.core.proposals[pid].f["resolved_target"].frozen_from_track == "trk-3"


def test_follow_contact_needs_friendly_pli():
    h = Harness()
    h.command("drone1", "follow", ctx=None, follow_uid="trk-9")
    assert h.live is None
