"""Scope guard (Hypothesis), retraction (C53, C99), dismiss disc, rates, teammate merge."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from _tak_helpers import T0, ManualClock, make_track
from edith_common.models import Feedback
from edith_companion.tak import TakConfig, TakService, cot
from edith_companion.tak import events as E
from edith_companion.tak.guard import Provenance, ScopeGuard
from edith_companion.tak.transports import MemoryTransport
from hypothesis import given, settings
from hypothesis import strategies as st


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


class EmuMemory(MemoryTransport):
    """A MemoryTransport the link monitor treats as mesh-emu: starts `lost`, goes `ok` on any
    inbound packet (an injected pong), `lost` after 3 s of silence."""

    name = "mesh-emu"


def _pong(tr, clk):
    tr.inject(cot.to_xml(E.build_pong(E.build_ping("companion-01", clk.now_ms()),
                                      clk.now_ms())).encode())


link_actions = st.tuples(st.just("link"), st.sampled_from(["lost", "ok"]))


@settings(max_examples=300, deadline=None)
@given(st.lists(st.one_of(actions, link_actions), max_size=30), st.booleans())
def test_guard_no_hostile_from_machine_no_cot_for_friend(seq, flaky_link):
    """Across any sequence of updates, feedback, ticks and (with `flaky_link`) link loss and
    recovery: no a-h-* without a human, and nothing but a retraction for a uid whose latest
    update was friend-associated or that is dismissed, including what a recovery flush sends."""
    clk = ManualClock()
    tr = EmuMemory() if flaky_link else MemoryTransport()
    svc = TakService(TakConfig(transport=tr.name), clk, transport=tr)
    if flaky_link:
        _pong(tr, clk)
    human_ok: set[str] = set()       # uids a human has reclassified
    assoc: dict[str, bool] = {}      # uid -> latest update carried assoc_friend_uid
    exists: set[str] = set()         # track ids the service holds state for
    dismissed: set[str] = set()      # uids dismissed and not undone
    for a in seq:
        n0 = len(tr.out)
        if a[0] == "track":
            t = a[1]
            if t.affiliation_src == "human":
                human_ok.add(t.cot_uid)
            assoc[t.cot_uid] = bool(t.assoc_friend_uid)
            if t.status != "new":
                exists.add(t.track_id)
            if t.track_id in exists and t.status == "dismissed" and not t.assoc_friend_uid:
                dismissed.add(t.cot_uid)
            svc.publish_track(t)
        elif a[0] == "fb":
            _, tid, verb, aff = a
            uid = f"EDITH-companion-01-trk-{tid}"
            if verb == "reclassify":
                human_ok.add(uid)
            if tid in exists and verb == "dismiss":
                dismissed.add(uid)
            elif verb == "undo_dismiss":
                dismissed.discard(uid)
            svc.on_feedback(_fb(tid, verb, clk, affiliation=aff if verb == "reclassify" else None))
        elif a[0] == "link":
            if not flaky_link:
                continue
            if a[1] == "lost":
                svc.monitor.force_lost(clk.now_ms())
            else:
                _pong(tr, clk)
        else:
            clk.advance(a[1])
            svc.tick()
        for raw in tr.out[n0:]:
            ev = cot.parse_xml(raw)
            if ev.type.startswith("a-h"):
                assert ev.uid in human_ok, ev
            if assoc.get(ev.uid) or ev.uid in dismissed:  # never described; at most a retraction
                assert ev.type == "t-x-d-d", ev


def test_recovery_flush_never_resends_friend_or_dismissed_track():
    """STK-1: a track published as unknown, updated during a TAK outage and then associated
    with a teammate (or dismissed) is only retracted on recovery, never re-described."""
    for late in ("friend", "dismiss"):
        clk, tr = ManualClock(), EmuMemory()
        svc = TakService(TakConfig(transport="mesh-emu"), clk, transport=tr)
        _pong(tr, clk)
        svc.publish_track(make_track("7", e=100))            # sent while ok → in the lookback
        svc.publish_track(make_track("8", e=300))            # an unrelated live track
        clk.advance(1.0)
        _pong(tr, clk)
        clk.advance(3.5)
        svc.tick()
        assert svc.link_state == "lost"
        svc.publish_track(make_track("7", e=102))            # queued
        clk.advance(1.0)
        if late == "friend":
            svc.publish_track(make_track("7", e=103, assoc_friend_uid="EDITH-SIM-tm-2"))
        else:
            svc.on_feedback(_fb("7", "dismiss", clk))
        n0 = len(tr.out)
        clk.advance(1.0)
        _pong(tr, clk)
        assert svc.link_state == "ok"
        got = [(e.uid[-5:], e.type) for e in map(cot.parse_xml, tr.out[n0:])]
        assert [g for g in got if g[0] == "trk-7"] == [("trk-7", "t-x-d-d")], (late, got)
        assert ("trk-8", "a-u-G") in got                      # the rest of the flush still goes
        assert svc.stats["flush_dropped"] >= 2


def test_recovery_flush_keeps_delete_before_an_undo():
    clk, tr = ManualClock(), EmuMemory()
    svc = TakService(TakConfig(transport="mesh-emu"), clk, transport=tr)
    _pong(tr, clk)
    svc.publish_track(make_track("7"))
    svc.monitor.force_lost(clk.now_ms())
    svc.on_feedback(_fb("7", "dismiss", clk))
    clk.advance(0.5)
    svc.on_feedback(_fb("7", "undo_dismiss", clk))
    n0 = len(tr.out)
    _pong(tr, clk)
    types = [e.type for e in map(cot.parse_xml, tr.out[n0:]) if e.uid.endswith("trk-7")]
    assert types[types.index("t-x-d-d"):][-1] == "a-u-G" and types.count("t-x-d-d") == 1, types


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


def test_delete_fallback_stale_now_is_sent():
    """STK-4: with the ATAK-CIV fallback on, a dismiss sends the delete and the last event
    re-sent already stale, and the guard records no refusal for it."""
    clk, tr = ManualClock(), MemoryTransport()
    svc = TakService(TakConfig(transport="memory", delete_fallback_stale_now=True), clk,
                     transport=tr)
    svc.publish_track(make_track("1"))
    clk.advance(2)
    svc.on_feedback(_fb("1", "dismiss", clk))
    d, f = _sent(tr)[-2:]
    assert d.type == "t-x-d-d"
    assert (f.type, f.uid, f.time_ms, f.stale_ms) == ("a-u-G", d.uid, clk.now_ms(), clk.now_ms())
    assert svc.guard.refusals == []
    # a retract that is not already stale is still refused: only expiry may use the track type
    ev = cot.parse_xml(tr.out[0])
    assert svc.guard.check(ev, Provenance("retract", "machine")) is not None


def test_malformed_teammate_pli_is_counted_not_fatal():
    """STK-5: an `a-f-G` PLI that fails TeammatePosition validation (empty uid, lon 200) or a
    callback that raises is counted in inbound_errors; later PLIs still merge."""
    svc, tr, clk = _svc()
    boom = []

    def cb(tp):
        if not boom:
            boom.append(tp)
            raise RuntimeError("callback bug")

    svc.on_teammate(cb)
    good = E.build_teammate(3, clk.now_ms(), 40.0695, -88.629, 177.0, callsign="VIKING 1-3")
    for bad in (good.with_(uid=""), good.with_(lon=200.0)):
        tr.inject(cot.to_xml(bad).encode())
    assert svc.stats["inbound_errors"] == 2 and svc.teammates == {}
    tr.inject(cot.to_xml(good).encode())          # callback raises: merged, counted
    tr.inject(cot.to_xml(good.with_(uid="EDITH-SIM-tm-4")).encode())
    assert svc.stats["inbound_errors"] == 3
    assert set(svc.teammates) == {"EDITH-SIM-tm-3", "EDITH-SIM-tm-4"}


def test_tcp_reader_survives_a_raising_handler():
    import asyncio

    from edith_companion.tak.transports import TcpTransport

    async def main():
        async def serve(_r, w):
            for k in (1, 2):
                w.write(cot.to_xml(E.build_ping(f"c{k}", T0)).encode() + b"\n")
                await w.drain()
                await asyncio.sleep(0.05)

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        t = TcpTransport(reconnect_s=0.05)
        t.addr = server.sockets[0].getsockname()[:2]
        got = []

        def on_packet(d):
            got.append(d)
            if len(got) == 1:
                raise ValueError("bad event")

        await t.start(on_packet)
        for _ in range(100):
            if len(got) >= 2:
                break
            await asyncio.sleep(0.02)
        await t.stop()
        server.close()
        return got

    assert len(asyncio.run(main())) >= 2


def test_mesh_mode_units_find_each_other():
    """STK-6: two companions on the field mesh with no ATAK both reach `ok` (the self PLI is
    the beacon), then exchange queued tracks."""

    class MeshMemory(MemoryTransport):
        name = "mesh"

        def send(self, data):
            super().send(data)
            self.peer.inject(data)

    clk = ManualClock()
    ta, tb = MeshMemory(), MeshMemory()
    ta.peer, tb.peer = tb, ta
    a = TakService(TakConfig(transport="mesh", companion_id="a"), clk, transport=ta)
    b = TakService(TakConfig(transport="mesh", companion_id="b"), clk, transport=tb)
    assert (a.link_state, b.link_state) == ("lost", "lost")
    a.publish_track(make_track("1", cot_uid="EDITH-a-trk-1"))   # queued while alone
    a.update_self(40.07, -88.63)
    b.update_self(40.07, -88.631)
    assert (a.link_state, b.link_state) == ("ok", "ok")
    assert "EDITH-a-trk-1" in {cot.parse_xml(d).uid for d in ta.out}
    for _ in range(60):  # 10 s PLIs keep both ok under the 12 s silence rule
        clk.advance(1)
        a.tick()
        b.tick()
    assert (a.link_state, b.link_state) == ("ok", "ok")


def test_outbox_survives_restart_caps_and_drops_expired(tmp_path, monkeypatch):
    """STK-7: the runtime outbox is a file in the run dir; it survives a reopen, drops rows
    already stale at open, and is bounded (oldest machine track rows first)."""
    from edith_companion.tak.link import Outbox

    monkeypatch.setenv("EDITH_RUN_DIR", str(tmp_path))
    clk = ManualClock()
    svc = TakService(TakConfig(transport="mesh-emu"), clk, transport=EmuMemory())
    svc.publish_track(make_track("1"))
    svc.on_feedback(_fb("1", "mark", clk))
    svc.outbox.close()
    path = tmp_path / "tak_outbox.sqlite"
    assert path.exists()
    ob = Outbox(str(path), now_ms=clk.now_ms() + 301_000)     # m-f row stale, h-e row not
    rows = ob.take(clk.now_ms() + 301_000)
    assert [cot.parse_xml(q.data).how for q in rows] == ["h-e"]
    assert all(q.restored for q in rows) and rows[0].prov.track_id == "1"
    assert ob.stats["dropped_expired"] == 1
    capped = Outbox(":memory:", max_rows=3)
    capped.enqueue("m", "track", T0, T0 + 9e9, b"mark")
    for k in range(4):
        capped.enqueue(f"u{k}", "track", T0, T0 + 9e9, f"mf{k}".encode(), droppable=True)
    assert len(capped) == 3
    rows = capped.take(T0)
    assert [q.data for q in rows] == [b"mark", b"mf2", b"mf3"]
    capped.done([q.seq for q in rows])
    assert capped.stats["dropped_cap"] == 2 and len(capped) == 0


def test_outbox_rows_survive_a_crash_mid_flush(tmp_path):
    """Rows leave the outbox only after they were sent. A process killed mid-flush (a batch
    taken and in flight, never acknowledged) leaves every row queued for the next open; a
    flush that dies inside a send keeps the unsent rows, and the restarted service still
    applies the R2-1 rules to them."""
    from edith_companion.tak.link import Outbox

    path = str(tmp_path / "ob.sqlite")
    ob = Outbox(path)
    for k in range(5):
        ob.enqueue(f"u{k}", "point", T0, T0 + 10**9, f"r{k}".encode())
    assert [q.data for q in ob.take(T0, 2)] == [b"r0", b"r1"]   # in flight, then kill -9
    ob.close()
    ob = Outbox(path)
    assert len(ob) == 5 and [q.data for q in ob.take(T0, 10)] == [b"r0", b"r1", b"r2", b"r3",
                                                                   b"r4"]
    ob.close()

    path = str(tmp_path / "tak_outbox.sqlite")
    clk, tr = ManualClock(), EmuMemory()
    a = TakService(TakConfig(transport="mesh-emu", outbox_path=path), clk, transport=tr)
    a.FLUSH_BATCH = 2
    for k in range(5):
        a.publish_track(make_track(str(k), e=100 + 50 * k))   # machine row, queued
        a.on_feedback(_fb(str(k), "mark", clk))                # human MARK, queued
    assert tr.out == [] and len(a.outbox) == 10

    def dying_send(data):
        if len(tr.out) == 3:
            raise SystemExit("power cut")                      # inside the second batch
        tr.out.append(data)
    tr.send = dying_send
    with pytest.raises(SystemExit):
        _pong(tr, clk)
    assert [(e.uid[-1], e.how) for e in _sent(tr)] == [("0", "m-f"), ("0", "h-e"), ("1", "m-f")]
    assert len(a.outbox) == 7                                  # only the sent rows are gone
    a.outbox.close()

    tr2 = EmuMemory()
    b = TakService(TakConfig(transport="mesh-emu", outbox_path=path), clk, transport=tr2)
    _pong(tr2, clk)
    again = [(e.uid[-1], e.how) for e in _sent(tr2) if not e.type.startswith("t-x-c-t")]
    assert again == [(str(k), "h-e") for k in range(1, 5)], again   # R2-1: no machine rows
    assert len(b.outbox) == 0 and b.guard.refusals == []


def test_recovery_flush_yields_to_the_loop_in_batches():
    """A 2 000-row recovery runs as a task, `FLUSH_BATCH` rows per loop turn; an event built
    meanwhile queues behind it, so the recovery order holds."""
    import asyncio

    async def main():
        clk, tr = ManualClock(), EmuMemory()
        svc = TakService(TakConfig(transport="mesh-emu"), clk, transport=tr)
        svc.FLUSH_BATCH = 100
        for k in range(2000):
            svc.publish_track(make_track(str(k), e=k % 500))      # queued (link never ok)
        turns = []

        async def other():
            while True:
                turns.append(len(tr.out))
                await asyncio.sleep(0)
        t = asyncio.create_task(other())
        await asyncio.sleep(0)
        _pong(tr, clk)
        assert tr.out == [] and svc._flushing is not None        # a task, not inline
        svc.publish_track(make_track("late", e=1))                # mid-flush: queued behind
        while svc._flushing is not None:
            await asyncio.sleep(0)
        t.cancel()
        return svc, tr, turns

    svc, tr, turns = asyncio.run(main())
    uids = [ev.uid.rsplit("-", 1)[-1] for ev in _sent(tr) if ev.type.startswith("a-")]
    assert uids[:2001] == [str(k) for k in range(2000)] + ["late"]
    assert len(set(turns)) >= 20, turns[:30]                      # other tasks ran in between
    assert len(svc.outbox) == 0 and svc.stats["flushes"] == 1

def test_outbox_enqueue_stays_cheap_at_the_cap(tmp_path):
    """R2-6: a full file outbox (20k rows of ~900 B) costs < 1 ms per enqueue on the loop, and
    rows that went stale while queued are pruned without waiting for a drain."""
    import statistics
    import time

    from edith_companion.tak.link import Outbox

    ob = Outbox(str(tmp_path / "ob.sqlite"), max_rows=20_000)
    blob = b"x" * 900
    for k in range(20_000):
        ob.enqueue(f"u{k % 50}", "track", T0, T0 + 10**9, blob, droppable=k % 3 > 0)
    ob.enqueue("self", "self", T0, T0 + 10**9, blob)
    costs = []
    for k in range(1000):
        t = time.perf_counter()
        ob.enqueue(f"u{k % 50}", "track" if k % 2 else "self", T0, T0 + 10**9, blob,
                   droppable=k % 2 == 1)
        costs.append(time.perf_counter() - t)
    assert len(ob) == 20_000 == ob.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
    assert statistics.median(costs) < 1e-3, statistics.median(costs)
    # structural, load-independent: no full scans on enqueue, no WAL checkpoint on the loop
    sql: list[str] = []
    ob.db.set_trace_callback(sql.append)
    ob.enqueue("u1", "self", T0, T0 + 10**9, blob)
    ob.enqueue("u2", "track", T0, T0 + 10**9, blob, droppable=True)
    ob.db.set_trace_callback(None)
    assert sql and not any("COUNT" in q for q in sql), sql
    for q in sql:
        if q.lstrip().startswith(("DELETE", "SELECT")):
            plan = " ".join(r[-1] for r in ob.db.execute("EXPLAIN QUERY PLAN " + q))
            assert "SCAN outbox" not in plan or "INDEX" in plan, (q, plan)
    assert ob.db.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
    for _ in range(Outbox.PRUNE_EVERY):   # an hour later: everything above is stale
        ob.enqueue("late", "track", T0 + 10**9, T0 + 2 * 10**9, blob)
    assert len(ob) <= Outbox.PRUNE_EVERY
    ob.close()


def test_cot_course_never_360():
    """STK-16: `atan2(-1e-18, 1) % 360 == 360.0` must not reach a Deg360 field."""
    ev = E.build_asset("c", T0, chip="D1", callsign="D1", lat=40, lon=-88, hae=0, vel_n=1.0,
                       vel_e=-1e-18)
    tr = E.build_track("c", T0, track_id="1", cls="person", lat=40, lon=-88, hae=0, ce=5,
                       alias="a", conf=0.5, vel_e=-1e-18, vel_n=1.0)
    assert ev.course == 0.0 and tr.course == 0.0


def test_restarted_service_flush_never_resends_friend_and_keeps_human_mark(tmp_path):
    """R2-1: a TakService restarted on the same outbox file has no track state. Queued rows
    carry their own provenance and association/dismissal state; with no live state the flush
    sends only deletes and human-provenance rows (the operator's MARK and reclassify)."""
    path = str(tmp_path / "tak_outbox.sqlite")
    clk, tr = ManualClock(), EmuMemory()
    a = TakService(TakConfig(transport="mesh-emu", outbox_path=path), clk, transport=tr)
    a.publish_track(make_track("7", e=100))                 # unknown, queued (link never ok)
    a.publish_track(make_track("9", e=300))
    a.publish_track(make_track("5", e=500))                 # later dismissed
    clk.advance(1.2)
    a.publish_track(make_track("7", e=101))
    a.on_feedback(_fb("9", "mark", clk))
    a.on_feedback(_fb("9", "reclassify", clk, affiliation="hostile"))
    a.on_feedback(_fb("5", "mark", clk))
    a.on_feedback(_fb("5", "dismiss", clk))
    clk.advance(1.0)
    a.publish_track(make_track("7", e=102, assoc_friend_uid="EDITH-SIM-tm-2"))  # now a friend
    a.update_self(40.07, -88.63)                            # machine PLI from the old run
    assert tr.out == [] and len(a.outbox) > 0
    a.outbox.close()                                        # crash / restart, same run dir

    clk.advance(2.0)
    tr2 = EmuMemory()
    b = TakService(TakConfig(transport="mesh-emu", outbox_path=path), clk, transport=tr2)
    _pong(tr2, clk)
    got = [(ev.uid.rsplit("-", 1)[-1], ev.type, ev.how) for ev in _sent(tr2)
           if not ev.type.startswith("t-x-c-t")]
    assert [g for g in got if g[0] == "7"] == [("7", "t-x-d-d", "h-g-i-g-o")]
    assert [g for g in got if g[0] == "5"] == [("5", "t-x-d-d", "h-g-i-g-o")]
    nine = [g for g in got if g[0] == "9"]
    assert nine and nine[-1] == ("9", "a-h-G", "h-e")       # the human MARK survives
    assert all(how != "m-f" for _u, _t, how in got)         # no machine rows without state
    assert not any(ev.type.startswith("a-f-G-U-C") for ev in _sent(tr2))
    assert b.guard.refusals == []


def test_explicit_outbox_path_wins_over_env(tmp_path, monkeypatch):
    """R2-10: the companion passes `<run_dir>/tak_outbox.sqlite`; that wins over $EDITH_RUN_DIR."""
    monkeypatch.setenv("EDITH_RUN_DIR", str(tmp_path / "env"))
    path = tmp_path / "run" / "tak_outbox.sqlite"
    path.parent.mkdir()
    svc = TakService(TakConfig(transport="mesh-emu", outbox_path=str(path)), ManualClock(),
                     transport=EmuMemory())
    svc.publish_track(make_track("1"))
    svc.outbox.close()
    assert path.exists() and not (tmp_path / "env").exists()
