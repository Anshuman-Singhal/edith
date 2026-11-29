"""Scope guard (Hypothesis), retraction (C53, C99), dismiss disc, rates, teammate merge."""

from __future__ import annotations

import re
from pathlib import Path

from _tak_helpers import T0, ManualClock, make_track
from edith_common.models import Feedback, Track
from hypothesis import given, settings
from hypothesis import strategies as st

from edith_companion.tak import TakConfig, TakService, cot
from edith_companion.tak import events as E
from edith_companion.tak.guard import Provenance, ScopeGuard
from edith_companion.tak.transports import MemoryTransport


def _svc():
    clk = ManualClock()
    tr = MemoryTransport()
    return TakService(TakConfig(transport="memory"), clk, transport=tr), tr, clk


def _sent(tr):
    return [cot.parse_xml(d) for d in tr.out]


def _fb(track_id, verb, clk, **kw):
    return Feedback(track_id=track_id, verb=verb, operator_id="op", method="voice",
                    alert_id="a1", ts_ms=clk.now_ms(), **kw)


# ------------------------------------------------------------------ scope guard
tracks = st.builds(
    lambda tid, cls, status, aff, src, assoc, e, n: make_track(tid, cls, e, n, status=status).model_copy(  # copy skips the I6 validator
update={"affiliation": aff, "affiliation_src": src, "assoc_friend_uid": assoc}),
    st.sampled_from(["1", "2", "3", "4"]), st.sampled_from(["person", "vehicle", "other"]),
    st.sampled_from(["new", "confirmed", "watched", "marked", "dismissed", "lost"]),
    st.sampled_from(["unknown", "friend", "neutral", "hostile"]),
    st.sampled_from(["machine", "human"]), st.one_of(st.none(), st.just("EDITH-SIM-tm-2")),
    st.floats(-500, 500), st.floats(-500, 500))
actions = st.one_of(tracks.map(lambda t: ("track", t)),
                    st.tuples(st.just("fb"), st.sampled_from(["1", "2", "3", "4"]),
                              st.sampled_from(["mark", "dismiss", "undo_dismiss", "reclassify"]),
                              st.sampled_from(["unknown", "hostile", "neutral"])),
                    st.tuples(st.just("tick"), st.floats(0, 40)))


@settings(max_examples=300, deadline=None)
@given(st.lists(actions, max_size=25))
def test_guard_no_hostile_from_machine_no_cot_for_friend(seq):
    svc, tr, clk = _svc()
    human_ok: set[str] = set()       # uids a human has reclassified
    assoc: dict[str, bool] = {}      # uid -> latest update carried assoc_friend_uid
    for a in seq:
        n0 = len(tr.out)
        if a[0] == "track":
            t = a[1]
            if t.affiliation_src == "human":
                human_ok.add(t.cot_uid)
            assoc[t.cot_uid] = bool(t.assoc_friend_uid)
            svc.publish_track(t)
        elif a[0] == "fb":
            _, tid, verb, aff = a
            if verb == "reclassify":
                human_ok.add(f"EDITH-companion-01-trk-{tid}")
            svc.on_feedback(_fb(tid, verb, clk, affiliation=aff if verb == "reclassify" else None))
        else:
            clk.advance(a[1])
            svc.tick()
        for raw in tr.out[n0:]:
            ev = cot.parse_xml(raw)
            if ev.type.startswith("a-h"):
                assert ev.uid in human_ok, ev
            if assoc.get(ev.uid):  # friend-associated: never described; at most a retraction
                assert ev.type == "t-x-d-d", ev


@settings(max_examples=300, deadline=None)
@given(st.from_regex(r"[a-z](-[A-Za-z]){0,6}", fullmatch=True),
       st.sampled_from(["m-g", "m-s", "m-f", "h-e", "h-g-i-g-o", "h-t"]),
       st.sampled_from(["self", "asset", "track", "spi", "point", "delete", "ping"]),
       st.sampled_from(["machine", "human", None]))
def test_guard_refuses_types_outside_table(typ, how, kind, src):
    g = ScopeGuard()
    ev = cot.CotEvent("u", typ, how, T0, T0 + 1000)
    ok = g.check(ev, Provenance(kind, src)) is None
    if typ.startswith("a-h"):
        assert not ok or src == "human"
    allowed = {("a-f-G-U-C", "m-g"), ("a-f-G-U-C", "m-s"), ("a-f-A-M-H-Q", "m-g"),
               ("a-f-A-M-H-Q", "m-s"), ("b-m-p-s-p-i", "m-g"), ("b-m-p-w", "h-e"),
               ("t-x-d-d", "h-g-i-g-o"), ("t-x-c-t", "h-g-i-g-o"), ("t-x-c-t-r", "h-g-i-g-o")}
    trackish = re.fullmatch(r"a-[uhnf]-G(-E-V)?", typ) and how in ("m-f", "h-e")
    if ok:
        assert (typ, how) in allowed or trackish
    else:
        assert g.refusals and g.refusals[-1]["reason"]


def test_guard_refusals_are_logged(caplog):
    g = ScopeGuard()
    t = make_track().model_copy(update={"affiliation": "hostile"})
    ev = E.build_track("companion-01", T0, track_id="7", cls="person", lat=40, lon=-88, hae=0,
                       ce=5, alias="c", conf=0.5, affiliation="hostile", affiliation_src="human")
    with caplog.at_level("WARNING", logger="edith.tak.guard"):
        assert g.check(ev, Provenance("track", t.affiliation_src)) is not None
    assert "a-h-*" in caplog.text
    assert g.check(ev, Provenance("track", "human", "EDITH-SIM-tm-2")) == "friend-associated track (C52)"
    assert g.check(ev.with_(type="a-x-G"), Provenance("track", "human")) is not None


def test_only_tak_builds_cot():
    """`tak/` is the only CoT egress: no other companion module writes CoT event markup."""
    root = Path(__file__).resolve().parents[2] / "edith_companion"
    bad = [p for p in root.rglob("*.py") if "tak" not in p.parts
           and re.search(r"<event |t-x-d-d|a-u-G", p.read_text())]
    assert not bad, bad


# ------------------------------------------------------------------ retraction
def test_dismiss_emits_delete_within_1s():
    svc, tr, clk = _svc()
    assert svc.publish_track(make_track("1")) == "sent"
    clk.advance(0.3)
    fb = _fb("1", "dismiss", clk)
    svc.on_feedback(fb)
    d = _sent(tr)[-1]
    assert (d.type, d.uid, d.forcedelete) == ("t-x-d-d", "EDITH-companion-01-trk-1", True)
    assert d.time_ms - fb.ts_ms <= 1000
    # nothing more for that uid, even if updates keep coming
    n = len(tr.out)
    clk.advance(2)
    svc.publish_track(make_track("1", status="confirmed"))
    svc.tick()
    assert len(tr.out) == n


def test_lost_unmarked_deletes_marked_sends_one_lkp():
    svc, tr, clk = _svc()
    svc.publish_track(make_track("1"))
    svc.publish_track(make_track("2", cls="vehicle", e=300))
    svc.on_feedback(_fb("2", "mark", clk))
    assert _sent(tr)[-1].how == "h-e"
    clk.advance(5)
    assert svc.publish_track(make_track("1", status="lost")) == "retracted"
    assert _sent(tr)[-1].type == "t-x-d-d"
    assert svc.publish_track(make_track("2", cls="vehicle", e=300, status="lost",
                                        last_seen_ms=clk.now_ms() - 1000)) == "lkp"
    lkp = _sent(tr)[-1]
    assert lkp.uid == "EDITH-companion-01-trk-2" and lkp.how == "h-e"
    assert lkp.remarks == f"EXERCISE LKP {cot.dtg(clk.now_ms() - 1000)}"
    assert lkp.stale_ms - lkp.time_ms == 900_000
    for _ in range(5):  # repeated loss reports and ticks: never a second LKP, never a delete
        clk.advance(40)
        svc.track_lost("2")
        svc.publish_track(make_track("2", cls="vehicle", e=300, status="lost"))
        svc.tick()
    tail = [e for e in _sent(tr) if e.uid == lkp.uid]
    assert sum(1 for e in tail if (e.remarks or "").startswith("EXERCISE LKP")) == 1
    assert all(e.type != "t-x-d-d" for e in tail)


def test_dismiss_disc_blocks_reacquisition_under_new_track_id():
    svc, tr, clk = _svc()
    svc.publish_track(make_track("1", e=100, n=200))
    svc.on_feedback(_fb("1", "dismiss", clk))
    clk.advance(30)
    n = len(tr.out)
    assert svc.publish_track(make_track("9", e=105, n=203)) == "disc"     # 5.8 m, same class
    assert len(tr.out) == n and svc.guard.refusals[-1]["reason"].startswith("inside a DISMISS")
    assert svc.publish_track(make_track("10", cls="vehicle", e=104, n=200)) == "sent"  # other cls
    assert svc.publish_track(make_track("11", e=100, n=225)) == "sent"    # 25 m away
    clk.advance(600)
    svc.tick()
    assert svc.publish_track(make_track("12", e=101, n=201)) == "sent"    # disc expired (10 min)


def test_undo_dismiss_republishes_and_clears_disc():
    svc, tr, clk = _svc()
    svc.publish_track(make_track("1"))
    svc.on_feedback(_fb("1", "dismiss", clk))
    svc.on_feedback(_fb("1", "undo_dismiss", clk))
    assert _sent(tr)[-1].type == "a-u-G"
    assert svc.publish_track(make_track("5", e=101)) == "sent"


def test_friend_associated_never_published_and_late_association_retracts():
    svc, tr, clk = _svc()
    assert svc.publish_track(make_track("1", assoc_friend_uid="EDITH-SIM-tm-2")) == "friend"
    assert tr.out == []
    svc.publish_track(make_track("2"))
    clk.advance(2)
    svc.publish_track(make_track("2", assoc_friend_uid="EDITH-SIM-tm-2"))
    assert [e.type for e in _sent(tr)] == ["a-u-G", "t-x-d-d"]
    clk.advance(40)
    svc.tick()
    assert len(tr.out) == 2


def test_rate_limit_heartbeat_and_reclassify():
    svc, tr, clk = _svc()
    svc.publish_track(make_track("1"))
    for _ in range(5):
        clk.advance(0.15)
        assert svc.publish_track(make_track("1", e=101)) == "pending"
    clk.advance(0.3)
    svc.tick()
    assert len(tr.out) == 2  # ≤1 Hz
    clk.advance(31)
    svc.tick()
    assert len(tr.out) == 3  # heartbeat ≥ every 30 s
    svc.on_feedback(_fb("1", "reclassify", clk, affiliation="hostile"))
    ev = _sent(tr)[-1]
    assert (ev.type, ev.how, ev.stale_ms - ev.time_ms) == ("a-h-G", "h-e", 900_000)
    assert svc.publish_track(make_track("3", cls="other")) == "refused"
    assert svc.publish_track(make_track("4", status="new")) == "unconfirmed"


def test_periodic_pli_and_teammate_merge():
    from edith_common.models import AssetState

    svc, tr, clk = _svc()
    got = []
    svc.on_teammate(got.append)
    svc.update_self(40.07, -88.63, 210.0)
    a = AssetState.model_validate({
        "asset_id": "drone1", "callsign": "DRONE 1", "chip": "D1", "kind": "quad",
        "link": {"state": "ok", "last_heard_ms": T0},
        "pos": {"lat": 40.07, "lon": -88.63, "alt_msl_m": 270.0, "alt_agl_m": 60.0},
        "att": {"roll_deg": 0, "pitch_deg": 0, "yaw_deg": 0},
        "vel_ned": {"n_mps": 0, "e_mps": 5, "d_mps": 0}, "battery_pct": 90,
        "mode": "AUTO.LOITER", "armed": True, "landed": False,
        "failsafe": {"dll_action": "return"}, "task": {}, "sensors": []})
    svc.publish_asset(a)
    svc.publish_spi("D1", 40.071, -88.63)
    for _ in range(20):
        clk.advance(0.5)
        svc.tick()
    by = {}
    for e in _sent(tr):
        by.setdefault(e.type, []).append(e)
    assert len(by["a-f-G-U-C"]) == 2            # 10 s PLI over 10 s
    assert 10 <= len(by["a-f-A-M-H-Q"]) <= 11   # 1 Hz
    assert by["a-f-A-M-H-Q"][0].hae == 237.0 and by["a-f-A-M-H-Q"][0].course == 90.0
    assert 10 <= len(by["b-m-p-s-p-i"]) <= 11
    tm = cot.to_xml(E.build_teammate(3, clk.now_ms(), 40.0695, -88.629, 177.0,
                                     callsign="VIKING 1-3"))
    tr.inject(tm.encode())
    tr.inject(tr.out[0])            # own echo ignored
    tr.inject(b"garbage")           # malformed: counted, not fatal
    assert [t.uid for t in got] == ["EDITH-SIM-tm-3"] and got[0].source == "sim"
    assert svc.teammates["EDITH-SIM-tm-3"].callsign == "VIKING 1-3"
    assert svc.stats["inbound_errors"] == 1
