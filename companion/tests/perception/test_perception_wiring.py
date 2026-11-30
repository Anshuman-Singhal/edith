"""`world.perception_wiring.PerceptionLoop` with a real bus, world, HudBridge/AlertEngine and
invariant monitor, plus a fake TAK (review round 1: PER-1/2/3/6/7/8/9/13/14, L31, I8 at
runtime, the inset feed)."""

from __future__ import annotations

import json
import random
import socket
import time
from types import SimpleNamespace

import numpy as np
import pytest
from _e_synth import K720, ORIGIN, Target, box_for, meta_for
from edith_common import schema
from edith_common.geo import enu_to_lla
from edith_common.models import AssetState, BinaryHeader, Feedback, Track
from edith_common.ports import port
from edith_companion.bus import Bus
from edith_companion.perception import detector as det
from edith_companion.perception.frame_source import Frame
from edith_companion.perception.pipeline import FeedConfig
from edith_companion.safety.monitor import InvariantMonitor
from edith_companion.world import World
from edith_companion.world.bridge import HudBridge
from edith_companion.world.perception_wiring import PerceptionLoop, track_alert

T0 = 1_800_000_000_000


class FakeTak:
    def __init__(self):
        self.calls: list[tuple[str, str, str | None]] = []

    def publish_track(self, t):
        self.calls.append((t.track_id, t.status, t.assoc_friend_uid))
        return "friend" if t.assoc_friend_uid else {"lost": "retracted"}.get(t.status, "sent")


class Clock:
    def __init__(self):
        self.t = T0

    def now_ms(self):
        return self.t


class Comp:
    def __init__(self):
        self.cfg = SimpleNamespace(companion_id="companion-01", assets=[
            SimpleNamespace(asset_id="drone1", instance=0)])
        self.bus = Bus()
        self.world = World(bus=self.bus)
        self.clock = Clock()
        self.bridge = HudBridge(self.bus)
        self.bridge.world = self.world
        self.gateway = SimpleNamespace(projector=self.bridge)
        self.tak = FakeTak()
        self.modules = {"alerts": self.bridge.engine, "tak": self.tak}
        self.warnings: list[str] = []
        self.safety = SimpleNamespace(monitor=InvariantMonitor(),
                                      core=SimpleNamespace(on_warning=self.warnings.append))
        self.events: list[tuple[str, object]] = []
        self.bus.subscribe("*", lambda t, m: self.events.append((t, m)))


@pytest.fixture
def comp(monkeypatch):
    monkeypatch.setenv("EDITH_PORT_BASE", str(random.randrange(100, 400) * 100))
    return Comp()


@pytest.fixture
def loop(comp):
    lp = PerceptionLoop(comp, ORIGIN)
    yield lp
    for f in lp.fs.values():
        f.close()
    for o in lp.od.values():
        o.close()


def frame(fid, t_ms, targets, yaw=0.0, asset="drone1", e=0.0, n=0.0):
    pose, meta = meta_for(asset, fid, t_ms, e, n, 60.0, yaw, -45.0)
    dets = []
    for tg in targets:
        b = box_for(pose, K720, *tg.at((t_ms - T0) / 1000), tg.h_m, tg.cls)
        if b is not None:
            u, v, bw, bh = b
            dets.append({"det_id": f"{asset}-{fid}-{tg.id}", "cls": tg.cls, "conf": 0.8,
                         "bbox_norm": [(u - bw / 2) / 1280, (v - bh) / 720, bw / 1280, bh / 720]})
    return meta, dets


def run(lp, comp, targets, n, start=0, **kw):
    """`n` frames at 2 Hz straight into `_process` (the socket path has its own test)."""
    for k in range(start, start + n):
        comp.clock.t = T0 + k * 500
        meta, dets = frame(k, comp.clock.t, targets, **kw)
        lp._process("drone1", meta, dets, comp.clock.t)
    return comp.clock.t


def current(comp):
    return comp.bridge.engine.view(comp.clock.t).current


def created(comp):
    return [m for t, m in comp.events if t == "alert.created"]


def set_operator(comp, e, n):
    lat, lon, _ = enu_to_lla(e, n, 0.0, ORIGIN)
    comp.world.operator.lat, comp.world.operator.lon = lat, lon


VEH = Target("v", "vehicle", 0.0, 110.0)


def make_track(tid="1", e=0.0, n=200.0, vn=0.0, last_seen_ms=T0) -> Track:
    lat, lon, _ = enu_to_lla(e, n, 0.0, ORIGIN)
    return Track(track_id=tid, alias=f"contact {tid}", cls="vehicle", conf=0.8, hits=4,
                 window=5, geo={"lat": lat, "lon": lon, "ce_m": 12.0},
                 vel={"e_mps": 0.0, "n_mps": vn}, geo_quality="metric", first_seen_ms=T0,
                 last_seen_ms=last_seen_ms, source_assets=["drone1"], status="confirmed",
                 novelty=1.0, affiliation="unknown", affiliation_src="machine",
                 cot_uid=f"EDITH-c-trk-{tid}", det_ids=["d1"])


# ---------------------------------------------------------------- PER-1 / PER-13 / PER-14
def test_empty_frames_over_udp_lose_a_track_and_bad_sidecars_are_skipped(comp, loop):
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    mp, dp = ("127.0.0.1", port("frame_meta", 0)), ("127.0.0.1", port("detections", 0))
    person = Target("p", "person", 0.0, 60.0)
    try:
        for k in range(16):
            comp.clock.t = T0 + k * 500
            meta, dets = frame(k, comp.clock.t, [person] if k < 6 else [])
            tx.sendto(b"{not json", mp)                       # PER-13: counted, not raised
            tx.sendto(json.dumps(meta).encode(), mp)
            tx.sendto(b"[]" if not dets and k % 2 else
                      json.dumps({"frame_id": k, "detections": dets}).encode(), dp)
            time.sleep(0.01)
            loop.tick(comp.clock.t)
            st = [t.status for t in comp.world.tracks.values()]
            if k == 5:
                assert st == ["confirmed"]
            if st == ["lost"]:
                break
    finally:
        tx.close()
    assert st == ["lost"] and comp.clock.t - (T0 + 5 * 500) <= 4_000
    assert loop.fs["drone1"].bad >= 6 and loop.stats["processed"] == k + 1
    assert comp.tak.calls[-1][1] == "lost" and current(comp) is None


def asset_state(task: dict) -> AssetState:
    return AssetState.model_validate({
        "asset_id": "drone1", "callsign": "DRONE 1", "chip": "D1", "kind": "quad",
        "link": {"state": "ok", "last_heard_ms": T0}, "pos": {"lat": 40.07, "lon": -88.63,
                                                               "alt_msl_m": 270, "alt_agl_m": 60},
        "att": {"roll_deg": 0, "pitch_deg": 0, "yaw_deg": 0},
        "vel_ned": {"n_mps": 0, "e_mps": 0, "d_mps": 0}, "battery_pct": 90,
        "mode": "AUTO.MISSION", "armed": True, "landed": False, "failsafe": {"dll_action": "return"},
        "task": task, "sensors": []})


def proposal(pid: str, *verbs: str) -> SimpleNamespace:
    """What the safety core publishes on `safety.proposal` (a CommandProposal's id and steps)."""
    return SimpleNamespace(proposal_id=pid, steps=[SimpleNamespace(verb=v) for v in verbs])


def fake_detections(loop) -> list:
    """Replace the detections socket with a queue the next poll drains."""
    q: list = []
    loop.od["drone1"].poll = lambda: [q.pop(0) for _ in range(len(q))]
    return q


def test_a_burst_is_decimated_on_frame_time(comp, loop):
    """Six empty batches 300 ms apart in one poll: the 2 Hz policy keeps frames 0, 2 and 4 by
    their capture time, whatever the poll timing (R2-2), and in frame order."""
    q = fake_detections(loop)
    for k in range(6):
        loop.fs["drone1"].push_meta(frame(k, T0 + k * 300, [])[0])
        q.append((k, []))
    loop.tick(T0 + 1_600)
    assert loop.stats["processed"] == 3 and loop.p.feeds["drone1"].last_t == T0 + 1_200


def test_tasked_feed_processes_every_batch_at_speed_4(comp, loop):
    """R2-2: at --speed 4 a 50 ms wall tick is 200 ms of sim time; gt sends a batch for every
    third 10 fps frame (its 4 Hz cap), 150 ms after capture. A tasked feed (4 Hz) processes
    them all, not the ~63 % a poll-time gate kept."""
    comp.bus.publish("safety.proposal", proposal("p1", "takeoff", "search"))
    comp.bus.publish("asset.state", asset_state({"proposal_id": "p1", "step_idx": 1,
                                                 "status": "search in_progress"}))
    q, fid, sent = fake_detections(loop), 0, 0
    for tick in range(150):                                 # 30 s of sim time
        now = comp.clock.t = T0 + tick * 200
        while T0 + fid * 100 <= now:                        # FrameMeta for every frame
            loop.fs["drone1"].push_meta(frame(fid, T0 + fid * 100, [])[0])
            fid += 1
        while T0 + sent * 300 + 150 <= now:                 # batches whose latency elapsed
            b = sent * 3
            q.append((b, frame(b, T0 + b * 100, [VEH])[1]))
            sent += 1
        loop.tick(now)
    assert sent >= 95 and loop.stats["processed"] >= 0.9 * sent, (loop.stats, sent)


def test_tasked_follows_the_runtime_task_status(comp, loop):
    """R2-3: AssetPorts writes `"<verb> <status>"`, and a sub-step (`arm`) or an earlier step can
    report after a later one. 4 Hz while the proposal runs; 2 Hz once its last step completes
    or a step fails, and after a stop (a hold has no proposal)."""
    def rate(pid, idx, status):
        task = {"step_idx": idx, "status": status} | ({"proposal_id": pid} if pid else {})
        comp.bus.publish("asset.state", asset_state(task))
        return loop.p.scheduler.rate_hz("drone1", T0 + 1_000)

    comp.bus.publish("safety.proposal", proposal("p1", "takeoff", "search"))
    assert rate("p1", 1, "search accepted") == 4.0
    assert rate("p1", 1, "search in_progress") == 4.0
    assert rate("p1", 0, "arm completed") == 4.0
    assert rate("p1", 1, "search completed") == 2.0
    comp.bus.publish("safety.proposal", proposal("p2", "takeoff", "observe"))
    assert rate("p2", 1, "observe in_progress") == 4.0
    assert rate("p2", 0, "takeoff completed") == 4.0
    assert rate("p2", 1, "observe failed") == 2.0
    assert rate("p2", 1, "observe in_progress") == 4.0
    assert rate(None, 0, "hold completed") == 2.0


def test_silent_feed_expires_its_tracks_and_withdraws_the_alert(comp, loop):
    t = run(loop, comp, [VEH], 6)
    assert current(comp) is not None
    loop.tick(t + 4_000)
    assert current(comp) is not None
    comp.clock.t = t + 5_100
    loop.tick(comp.clock.t)
    assert [x.status for x in comp.world.tracks.values()] == ["lost"]
    assert current(comp) is None and comp.tak.calls[-1][1] == "lost"


# ---------------------------------------------------------------- PER-2 (I8)
def test_alert_withdrawn_when_the_track_becomes_friend_associated(comp, loop):
    tm = Target("tm", "person", 5.0, 60.0)
    lat, lon, _ = enu_to_lla(5.0, 60.0, 0.0, ORIGIN)
    loop.p.on_teammate({"uid": "tm1", "pos": {"lat": lat, "lon": lon}, "ts_ms": T0 - 40_000})
    set_operator(comp, -300.0, -300.0)              # keep the self PLI out of it
    t = run(loop, comp, [tm], 5)
    assert current(comp) is not None                # stale PLI: alerted
    loop.p.on_teammate({"uid": "tm1", "pos": {"lat": lat, "lon": lon}, "ts_ms": t})
    run(loop, comp, [tm], 1, start=5)
    assert current(comp) is None and comp.bridge.engine.view(comp.clock.t).queue_count == 0
    assert comp.tak.calls[-1][2] == "tm1"           # TAK sees it to retract its CoT
    assert comp.safety.monitor.violations == [] and comp.safety.monitor.n > 0


# ---------------------------------------------------------------- PER-3
def test_caution_contact_that_closes_inside_150m_escalates_in_place(comp, loop):
    set_operator(comp, 0.0, -300.0)                 # 410 m away
    run(loop, comp, [VEH], 6)
    a = current(comp)
    assert (a.tier, a.kind) == ("caution", "new_contact")
    comp.bus.publish("glasses.hud.event", {"body": SimpleNamespace(
        kind="card_shown", ref="p1", ts_ms=comp.clock.t)})
    set_operator(comp, 0.0, -10.0)                  # the operator walks up: 120 m
    inval = []
    comp.bus.subscribe("safety.invalidate", lambda _t, m: inval.append(m))
    run(loop, comp, [VEH], 1, start=6)
    b = current(comp)
    assert (b.alert_id, b.tier, b.kind, b.gesture_dismiss) == (a.alert_id, "warning",
                                                               "contact_close", False)
    assert comp.warnings == [a.alert_id] and inval
    assert [m["tier"] for m in created(comp)] == ["caution"]     # one alert, escalated


def test_track_alert_signals_vary():
    t = make_track(n=200.0, vn=-8.0, last_seen_ms=T0 - 4_000)
    a = track_alert(t, ORIGIN.lat, ORIGIN.lon, T0, "D1")
    assert 0.7 < a.signals.closing <= 1.0 and 0.45 < a.signals.recency < 0.55


# ---------------------------------------------------------------- PER-7 / PER-8 / S5
def test_dismissed_track_stays_dismissed_and_published_tracks_keep_updating(comp, loop):
    set_operator(comp, 0.0, -150.0)
    other = Target("o", "vehicle", 12.0, 110.0)           # inside the 15 m disc
    run(loop, comp, [VEH, other], 6)
    a = current(comp)
    tid = a.ref.track_id
    oid = next(k for k in comp.world.tracks if k != tid)
    eng = comp.bridge.engine
    eng.on_hud_event(SimpleNamespace(kind="alert_shown", ref=a.alert_id, ts_ms=comp.clock.t),
                     comp.clock.t)
    comp.bus.publish("feedback.dismiss", Feedback(track_id=tid, verb="dismiss",
                                                  operator_id="op", method="voice",
                                                  alert_id=a.alert_id, ts_ms=comp.clock.t))
    eng.respond("dismiss", comp.clock.t)
    n_alerts = len(created(comp))
    n_other = sum(1 for c in comp.tak.calls if c[0] == oid)
    run(loop, comp, [VEH, other], 4, start=6)
    assert comp.world.tracks[tid].status == "dismissed"         # PER-8
    assert len(created(comp)) == n_alerts                       # sticky for the dismissed id
    assert comp.world.tracks[oid].status == "confirmed"
    calls = [c for c in comp.tak.calls if c[0] == oid]
    assert len(calls) == n_other + 4                            # never frozen by the disc


def test_new_track_in_a_dismiss_disc_is_held_then_alerted_once_outside(comp, loop):
    """L31: one owner (the engine disc, 15 m). A new vehicle crossing a dismissed spot gets
    no alert and no CoT while inside it, and is alerted once it has driven out."""
    set_operator(comp, 0.0, -150.0)
    eng = comp.bridge.engine
    parked = make_track(tid="900", e=0.0, n=110.0)
    al = track_alert(parked, comp.world.operator.lat, comp.world.operator.lon, T0, "D1")
    eng.offer(al, T0, parked)
    eng.on_hud_event(SimpleNamespace(kind="alert_shown", ref=al.alert_id, ts_ms=T0), T0)
    eng.respond("dismiss", T0)
    mover = Target("m", "vehicle", -4.0, 108.0, ve=4.0)
    run(loop, comp, [mover], 4)                                 # confirmed inside the disc
    tid = next(iter(comp.world.tracks))
    assert comp.world.tracks[tid].status == "confirmed" and current(comp) is None
    assert comp.tak.calls == []
    run(loop, comp, [mover], 14, start=4)                       # ~ +30 m east: outside
    assert current(comp) is not None and current(comp).ref.track_id == tid
    assert comp.tak.calls and comp.tak.calls[0][0] == tid


# ---------------------------------------------------------------- PER-9
def test_pseudo_feed_never_reaches_tak_and_poseless_tracks_are_not_alerted(comp, loop):
    loop.p.add_feed(FeedConfig("replay1", "pseudo"))
    for k in range(6):
        meta = {"frame_id": k, "t_capture_ms": T0 + k * 500, "w": 1280, "h": 720}
        dets = [{"det_id": f"r-{k}", "cls": "person", "conf": 0.8,
                 "bbox_norm": [0.5, 0.5, 0.02, 0.06]}]
        loop._process("replay1", meta, dets, T0 + k * 500)
    assert loop.p.tracks()[0]["status"] == "confirmed"
    assert comp.tak.calls == [] and current(comp) is None and not comp.world.tracks


# ---------------------------------------------------------------- inset
def test_feeds_and_inset_video_from_the_decoded_drone_frame(comp, loop):
    set_operator(comp, 0.0, -150.0)
    t = run(loop, comp, [VEH], 6)
    meta, _ = frame(6, t, [])
    img = np.full((720, 1280, 3), 80, np.uint8)
    loop.fs["drone1"].latest = Frame(6, 0, img, meta, "sei")
    loop.tick(t)
    (fv,) = comp.world.feeds
    assert fv.asset_id == "drone1" and [b.alias for b in fv.boxes] == ["contact 1"]
    assert all(0 <= x <= 1 for x in fv.boxes[0].bbox_norm)
    hs = comp.bridge.project(comp.world, t, 1)
    assert hs.inset is not None and hs.inset.stream == "video.down/drone1"
    assert [b.alias for b in hs.inset.boxes] == ["contact 1"]
    out = loop.video_frames(t)
    assert [h["stream"] for h, _ in out] == ["video.down/drone1", hs.inset.crop_stream]
    for h, jpg in out:
        BinaryHeader.model_validate(h)
        assert jpg[:2] == b"\xff\xd8"
    assert loop.video_frames(t) == []                            # same frame: not re-sent


# ---------------------------------------------------------------- PER-6 / PER-10
class _FakeYolox:
    size, model, sha = 416, "fake", "0" * 64

    def infer(self, img):          # one person per tile near the tile's bottom-left edge
        h, w = img.shape[:2]
        return [det.RawDet(-6.0, h * 0.6, 20.0, h * 0.75, 0.8, "person")]


def test_yolox_clip_keeps_bbox_inside_the_frame():
    td = det.TiledDetector(_FakeYolox())
    raw = td.detect(np.zeros((720, 1280, 3), np.uint8))
    meta = {"frame_id": 3, "t_capture_ms": T0, "asset_id": "drone1"}
    for d in td.to_detections(raw, meta, T0, T0 + 5, "yx"):
        schema.validate("Detection", d)
        assert d["bbox_norm"][0] >= 0


def test_missing_model_is_a_clear_startup_error(tmp_path):
    with pytest.raises(FileNotFoundError, match="fetch models"):
        det.load_companion_detector(tmp_path / "nope.onnx")


def _stream_into(loop, comp, n=40):
    from test_perception_frame_source import stream
    fs = loop.fs["drone1"]
    for fid, pkts in stream(n):
        comp.clock.t = T0 + fid * 100
        _, m = meta_for("drone1", fid, comp.clock.t, 0.0, 0.0, 60.0, 0.0, -45.0)
        fs.push_meta(m)
        for p in pkts:
            fs.push_rtp(p)
        loop.tick(comp.clock.t)
        time.sleep(0.002)
    for _ in range(200):
        if not loop.fd.jobs:
            break
        time.sleep(0.01)
    loop.tick(comp.clock.t + 100)


def test_companion_yolox_path_decodes_rtp_and_feeds_tracks(comp, monkeypatch):
    seen = []
    fd = det.FrameDetector(det.TiledDetector(_FakeYolox()), comp.clock.now_ms)
    lp = PerceptionLoop(comp, ORIGIN, detector="yolox", frame_detector=fd)
    orig = lp._process
    monkeypatch.setattr(lp, "_process", lambda a, m, d, now: (seen.append(d), orig(a, m, d, now)))
    try:
        _stream_into(lp, comp)
    finally:
        fd.close()
        for f in lp.fs.values():
            f.close()
        for o in lp.od.values():
            o.close()
    assert len(seen) >= 3 and all(len(d) >= 1 for d in seen)
    for d in seen[0]:
        schema.validate("Detection", d)
        assert d["infer"]["placement"] == "companion"
    assert lp.p.tracks()


class _BrokenYolox(_FakeYolox):
    def infer(self, img):
        raise RuntimeError("ORT: bad input shape")


def test_yolox_inference_errors_are_logged_counted_and_surfaced(comp, caplog):
    """R2-5: a model that fails on every frame is not silent: the failure is logged, counted
    in the stats (`/healthz`), published as `perception.error`, and after repeated failures the
    HUD gets a WARNING toast."""
    fd = det.FrameDetector(det.TiledDetector(_BrokenYolox()), comp.clock.now_ms)
    lp = PerceptionLoop(comp, ORIGIN, detector="yolox", frame_detector=fd)
    try:
        with caplog.at_level("ERROR"):
            _stream_into(lp, comp)
    finally:
        fd.close()
        for f in lp.fs.values():
            f.close()
        for o in lp.od.values():
            o.close()
    n = lp.stats["detector_errors"]
    assert n >= det.ERROR_TOAST_AFTER and fd.errors == n and not lp.p.tracks()
    assert "YOLOX inference failed" in caplog.text and "bad input shape" in caplog.text
    errs = [m for t, m in comp.events if t == "perception.error"]
    assert errs and errs[0]["asset_id"] == "drone1" and "bad input shape" in errs[0]["error"]
    assert comp.world.toast["tier"] == "warning" and "DETECTOR" in comp.world.toast["text"]


@pytest.mark.skipif(not det.MODEL_PATH.is_file(), reason="models/ not fetched")
def test_real_yolox_tiny_on_a_synthetic_stream(comp, monkeypatch):
    seen = []
    lp = PerceptionLoop(comp, ORIGIN, detector="yolox")
    orig = lp._process
    monkeypatch.setattr(lp, "_process", lambda a, m, d, now: (seen.append(d), orig(a, m, d, now)))
    try:
        _stream_into(lp, comp, n=20)
    finally:
        lp.fd.close()
        for f in lp.fs.values():
            f.close()
        for o in lp.od.values():
            o.close()
    assert seen
    for ds in seen:
        for d in ds:
            schema.validate("Detection", d)
