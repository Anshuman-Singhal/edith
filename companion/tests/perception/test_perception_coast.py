"""L31 / PER-1: confirmed tracks are lost after 8 s with no hit, once their CE90 exceeds
max(50 m, 2 × CE90 at the last hit), after 7 in-view empty frames, or when their feed is silent
for 5 s; PER-4 fusion refresh cost; PER-12 merge keeps the earlier-confirmed id; PER-15 lost
tracks are forgotten after 5 min."""

import numpy as np
from _e_synth import K720, ORIGIN, Target, box_for, meta_for
from edith_companion.perception import fusion as fusion_mod
from edith_companion.perception.fusion import Fusion
from edith_companion.perception.geo import ce90_from_cov
from edith_companion.perception.pipeline import FORGET_MS, Perception, alert_eligible
from edith_companion.perception.tracker import KTrack, Meas, TrackerParams

T0 = 1_000_000
VEH = Target("v", "vehicle", 0.0, 200.0)


def frame(t_ms, fid, yaw, with_det, h=80.0, pitch=-40.0, tg=VEH, asset="d1"):
    pose, meta = meta_for(asset, fid, t_ms, 0.0, 0.0, h, yaw, pitch)
    dets = []
    if with_det:
        b = box_for(pose, K720, tg.e, tg.n, 1.5, tg.cls)
        u, v, bw, bh = b
        dets = [{"det_id": f"{asset}-{fid}", "cls": tg.cls, "conf": 0.8,
                 "bbox_norm": [(u - bw / 2) / 1280, (v - bh) / 720, bw / 1280, bh / 720]}]
    return meta, dets


def confirmed(p, n=6, **kw):
    out = []
    for i in range(n):
        m, d = frame(T0 + i * 500, i, 0.0, True, **kw)
        out = p.process(kw.get("asset", "d1"), m, d)
    assert out[0]["status"] == "confirmed"
    return out[0], T0 + (n - 1) * 500


def test_out_of_view_confirmed_track_is_lost_within_8s_with_bounded_ce():
    p = Perception(ORIGIN)
    first, t_hit = confirmed(p)
    ce_hit = first["geo"]["ce_m"]
    last = None
    for i in range(6, 60):
        t = T0 + i * 500
        m, _ = frame(t, i, 180.0, False)          # camera turned away: object out of view
        out = p.process("d1", m, [])
        if out and out[0]["status"] == "lost":
            break
        last = out[0]
        assert alert_eligible(last)
    assert out and out[0]["status"] == "lost", "never lost"
    assert t - t_hit <= 8_500
    assert last["geo"]["ce_m"] <= max(50.0, 2 * ce_hit) + 1.0


def test_in_view_confirmed_track_with_no_detections_is_lost_after_7_empty_frames():
    p = Perception(ORIGIN)
    person = Target("p", "person", 0.0, 150.0)
    confirmed(p, tg=person)
    for k in range(1, 9):
        m, _ = frame(T0 + (5 + k) * 500, 5 + k, 0.0, False, tg=person)
        out = p.process("d1", m, [])
        if out[0]["status"] == "lost":
            break
    assert k == 7


def test_ce_cap_loses_a_coasting_track_before_8s():
    tr_p = TrackerParams()
    m = Meas("d", "vehicle", 0.9, np.zeros(2), np.eye(2) * 25.0, 0)
    k = KTrack(m, tr_p)
    k.confirmed = True
    ce = ce90_from_cov(k.P[:2, :2])
    _, P = k.predicted(7_000)
    assert ce90_from_cov(P[:2, :2]) > max(50.0, 2 * ce)   # vehicle σ_a = 3 m/s²
    assert k.is_lost(7_000, P) and not k.is_lost(1_000, k.predicted(1_000)[1])


def test_silent_feed_tracks_expire():
    p = Perception(ORIGIN)
    first, t_hit = confirmed(p)
    assert p.expire(t_hit + 4_000) == []
    out = p.expire(t_hit + 5_001)
    assert [(o["track_id"], o["status"]) for o in out] == [(first["track_id"], "lost")]
    assert p.tracks() == [] and p.expire(t_hit + 6_000) == []


def test_lost_tracks_are_forgotten_after_5_min():
    p = Perception(ORIGIN)
    _, t_hit = confirmed(p)
    p.expire(t_hit + 6_000)
    assert p.tracks(include_lost=True)
    p.expire(t_hit + FORGET_MS + 1)
    assert p.tracks(include_lost=True) == [] and not p.fusion.tracks
    assert not p._pub and not p._alias and not p._nov
    assert not p.feeds["d1"].tracker.lost


def _kt(e, t, confirmed=False):
    k = KTrack(Meas("d", "person", 0.9, np.array([e, 0.0]), np.eye(2) * 4.0, t), TrackerParams())
    k.confirmed = confirmed
    return k


def test_merge_keeps_the_earlier_confirmed_fused_track():
    f = Fusion()
    b = _kt(40.0, 1000)                      # D2, beyond the 25 m fusion cap: its own track
    f.update("D2", [b], [], 1000)
    a = _kt(0.0, 1000, confirmed=True)       # D1, confirmed first
    f.update("D1", [a], [], 1000)
    fid_b, fid_a = f._map[("D2", b.id)], f._map[("D1", a.id)]
    assert fid_b < fid_a and f.tracks[fid_a].confirmed_ms == 1000
    b.x[0], b.confirmed = 1.0, True          # D2's estimate converges onto the same object
    f.update("D2", [b], [], 1500)
    assert not f.tracks[fid_a].lost and f.tracks[fid_b].lost
    assert f.tracks[fid_a].confirmed_ms == 1000


def test_merge_pass_refreshes_each_track_once(monkeypatch):
    """PER-4: O(N) refreshes per update, not O(N²) (30 + 30 tracks took 153 ms per frame)."""
    f = Fusion()
    n = 30
    f.update("D1", [_kt(i * 100.0, 1000) for i in range(n)], [], 1000)
    f.update("D2", [_kt(i * 100.0 + 50.0, 1000) for i in range(n)], [], 1000)
    calls = []
    orig = Fusion._refresh
    monkeypatch.setattr(fusion_mod.Fusion, "_refresh",
                        lambda self, ft, t: (calls.append(1), orig(self, ft, t)))
    f.update("D1", [k for ft in f.tracks.values() for a, k in ft.members.items()
                    if a == "D1"], [], 1500)
    assert len(f.live()) == 2 * n and len(calls) <= 2 * (2 * n)


def test_geo_quality_switch_reports_the_old_tracks_lost():
    """R2-9: a feed whose FrameMeta switches geo_quality mid-stream restarts its tracker; its
    old tracks come back from that frame as `lost` (and leave fusion), not orphaned live."""
    p = Perception(ORIGIN)
    first, t = confirmed(p)
    meta = {"frame_id": 99, "t_capture_ms": t + 500, "w": 1280, "h": 720,
            "geo_quality": "pseudo"}
    out = p.process("d1", meta, [])
    assert [(o["track_id"], o["status"]) for o in out] == [(first["track_id"], "lost")]
    assert p.tracks() == [] and not [f for f in p.fusion.tracks.values() if not f.lost]
    assert p.feeds["d1"].cfg.geo_quality == "pseudo" and p.feeds["d1"].tracker.tracks == []
