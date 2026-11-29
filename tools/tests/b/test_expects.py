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
