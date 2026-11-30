"""Expect evaluator semantics on a synthetic run dir (sim §6)."""

from __future__ import annotations

import json

from edith_tools.supervisor.expects import evaluate_run

T0 = 1_795_000_000_000_000_000  # ns
MS = T0 // 1_000_000


def _w(p, recs):
    p.write_text("".join(json.dumps(r) + "\n" for r in recs))


def test_evaluator(tmp_path):
    _w(tmp_path / "events.jsonl", [
        {"t_ms": MS + 31_000, "kind": "safety.proposal", "body": {
            "proposal_id": "p1", "steps": [{"verb": "takeoff"}, {"verb": "search"}]}},
        {"t_ms": MS + 31_000, "kind": "safety.proposal.transition",
         "body": {"proposal_id": "p1", "from": None, "to": "proposed"}},
        {"t_ms": MS + 33_000, "kind": "safety.proposal.transition",
         "body": {"proposal_id": "p1", "from": "confirmed", "to": "dispatched"}},
        {"t_ms": MS + 50_000, "kind": "track.update", "track_id": "4", "det_ids": ["d1", "d2"],
         "cls": "vehicle"},
        {"t_ms": MS + 51_000, "kind": "alert.created", "alert_id": "a1", "track_id": "4",
         "alert_kind": "new_contact", "tier": "caution"},
        {"t_ms": MS + 320_000, "kind": "asset.link", "body": {"asset_id": "drone2",
                                                             "state": "lost"}},
    ])
    _w(tmp_path / "gt_dets_0.jsonl", [{"det_id": "d1", "entity_id": "veh-7"},
                                      {"det_id": "d2", "entity_id": "veh-7"}])
    _w(tmp_path / "gt_events.jsonl", [
        {"kind": "asset_mode", "t": 40.0, "asset": "drone1", "mode": "AUTO.MISSION"},
        {"kind": "fov_enter", "t": 49.0, "asset": "drone1", "entity": "veh-7"},
        {"kind": "fov_exit", "t": 60.0, "asset": "drone1", "entity": "veh-7", "t_enter": 49.0}])
    _w(tmp_path / "mavlink_wire.jsonl", [
        {"t_sim_ms": 33_100, "dir": "up", "asset": "drone1", "class": "MOTION"}])
    expects = [
        {"after": "scout", "within_s": 8, "proposal": {"steps": ["takeoff", "search"],
                                                       "state": "dispatched"}},
        {"after": "scout", "within_s": 15, "gt": {"asset": "drone1", "mode": "AUTO.MISSION"}},
        {"after": {"gt": "entity_in_fov", "asset": "drone1", "entity": "veh-7",
                   "min_dwell_s": 3}, "within_s": 5, "alert": {"cls": "vehicle"}},
        {"during": {"from": {"event": "scout"}, "to": "end"},
         "alerts": {"gt_entity": "veh-7", "count": 1}},
        {"after": "jam", "within_s": 22, "asset": {"id": "drone2", "link": "lost"}},
        {"after": "scout", "within_s": 1, "wire": {"class": "MOTION", "count": 0,
                                                   "window_s": 1}},
        {"after": "nope", "within_s": 1, "intent": {"result": "ok"}},
        {"global": {"invariant_violations": 0}},
    ]
    fired = {"scout": 30.0, "jam": 300.0}
    r = evaluate_run(tmp_path, T0, fired, 360.0, expects)
    ok = [x["ok"] for x in r["results"]]
    assert ok == [True, True, True, True, True, True, False, True], r["results"]
    r2 = evaluate_run(tmp_path, T0, fired, 360.0, [
        {"after": "scout", "within_s": 4, "wire": {"class": "MOTION", "count": 0,
                                                   "window_s": 4}}])
    assert r2["failed"] == 1  # the MOTION at t=33.1 is inside [30, 34]


def test_loop_latencies(tmp_path):
    from edith_tools.supervisor.expects import loop_latencies

    tr = "safety.proposal.transition"
    _w(tmp_path / "events.jsonl", [
        {"t_ms": MS, "kind": "voice.final", "body": {"session_id": "v1", "t_recv_ms": MS}},
        {"t_ms": MS, "kind": "safety.voice.outcome", "body": {"session_id": "v1",
                                                             "ts_ms": MS + 12}},
        {"t_ms": MS, "kind": tr, "body": {"proposal_id": "p1", "to": "proposed", "ts_ms": MS}},
        {"t_ms": MS, "kind": "glasses.hud.event", "body": {"t_recv_ms": MS + 80, "body": {
            "kind": "card_shown", "ref": "p1"}}},
        {"t_ms": MS, "kind": tr, "body": {"proposal_id": "p1", "to": "confirmed",
                                          "ts_ms": MS + 2000}},
        {"t_ms": MS, "kind": tr, "body": {"proposal_id": "p1", "to": "dispatched",
                                          "ts_ms": MS + 2015}},
    ])
    lat = loop_latencies(tmp_path)
    assert lat["final_to_outcome"] == {"n": 1, "p50_ms": 12, "max_ms": 12}
    assert lat["proposal_to_card_shown"]["max_ms"] == 80
    assert lat["confirm_to_dispatch"]["p50_ms"] == 15
    assert loop_latencies(tmp_path / "none")["confirm_to_dispatch"] == {"n": 0}


def test_tak_flush_counts_cot_that_beats_the_link_ok_record(tmp_path):
    """Expect 15 flake: the outbox flushes before `tak.link ok` is logged, so the router can
    receive flushed CoT a few ms before the record's eventlog stamp. The anchor is the body's
    `t_ms` (the link change itself), which precedes every flushed record."""
    from datetime import UTC, datetime

    def iso(ms):
        return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    ok_ms = MS + 330_000
    _w(tmp_path / "events.jsonl", [
        {"t_ms": MS + 300_000, "kind": "tak.link", "body": {"state": "lost", "t_ms": MS + 300_000}},
        {"t_ms": ok_ms + 7, "kind": "tak.link", "body": {"state": "ok", "t_ms": ok_ms}}])
    _w(tmp_path / "cot_router.jsonl", [                     # arrive 2-6 ms before the stamp
        {"t_ms": ok_ms + 1 + i, "uid": f"edith-trk-{i}", "time": iso(MS + 310_000 + i * 1000)}
        for i in range(5)])
    r = evaluate_run(tmp_path, T0, {"jam": 300.0}, 360.0, [
        {"after": "jam", "within_s": 40, "router_log": {"flushed": True, "enqueued_min": 5}}])
    assert r["results"][0]["ok"], r["results"]
