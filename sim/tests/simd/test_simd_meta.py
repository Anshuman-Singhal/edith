"""D7 sidecar acceptance: nav-noise statistics (incl. rel_alt_m and the gimbal horizon, C96)
within 10% of σ, schema validity of FrameMeta / FrameTruth, the MAVLink truth tap, and the
daemon wiring (FrameTruth JSONL, gt_detector, SDP)."""

from __future__ import annotations

import json
import math
import socket

import numpy as np
from edith_common.models import FrameMeta, FrameTruth
from edith_sim.simd.camera import CameraFeed, NavNoise
from edith_sim.simd.geometry import Pose
from edith_sim.simd.tap import MavTap, PoseHistory
from pymavlink.dialects.v20 import common as mavlink
from simd_helpers import ORIGIN, asset, pose_fn, world


def test_nav_noise_statistics_match_sigma():
    nav = NavNoise.from_profile()
    assert (nav.sigma_rp_deg, nav.sigma_yaw_deg, nav.sigma_alt_m, nav.skew_ms_max) == (1, 3, 1.5, 50)
    cam = CameraFeed(asset(), ORIGIN, video=False, host=None, seed=3)
    base = pose_fn()
    asked: list[float] = []

    def pa(t: float) -> Pose:
        asked.append(t)
        return base(t)

    err = {k: [] for k in ("roll", "pitch", "yaw", "alt_msl", "alt_agl", "rel_alt", "gimbal", "skew")}
    for _ in range(4000):
        r = cam.step(pa, [])
        m, mt = r["meta"], r["meta_true"]
        pe, pt = m["pose_est"], mt["pose_est"]
        err["roll"].append(pe["roll_deg"] - pt["roll_deg"])
        err["pitch"].append(pe["pitch_deg"] - pt["pitch_deg"])
        err["yaw"].append((pe["yaw_deg"] - pt["yaw_deg"] + 180) % 360 - 180)
        err["alt_msl"].append(pe["alt_msl_m"] - pt["alt_msl_m"])
        err["alt_agl"].append(pe["alt_agl_m"] - pt["alt_agl_m"])
        err["rel_alt"].append(m["rel_alt_m"] - mt["rel_alt_m"])
        err["gimbal"].append(m["gimbal"]["pitch_deg"] - mt["gimbal"]["pitch_deg"])
        err["skew"].append((asked[-2] - asked[-1]) * 1000)    # true-pose call, then t − skew
    sig = {"roll": 1.0, "pitch": 1.0, "yaw": 3.0, "alt_msl": 1.5, "alt_agl": 1.5, "rel_alt": 1.5,
           "gimbal": 1.0}
    for k, s in sig.items():
        a = np.array(err[k])
        assert abs(a.std() / s - 1) <= 0.10, (k, a.std())
        assert abs(a.mean()) <= 0.1 * s, (k, a.mean())
    sk = np.array(err["skew"])
    assert sk.min() >= 0 and sk.max() <= 50 and abs(sk.mean() - 25) <= 2.5


def test_meta_and_truth_validate_against_schema(tmp_path):
    cam = CameraFeed(asset(), ORIGIN, video=False, host=None, run_dir=tmp_path)
    for _ in range(5):
        r = cam.step(pose_fn(vn=2.0), world())
        FrameMeta.model_validate(r["meta"])
        FrameMeta.model_validate(r["meta_true"])
        FrameTruth.model_validate(r["truth"])
    cam.close()
    lines = (tmp_path / "frame_truth_0.jsonl").read_text().splitlines()
    assert len(lines) == 5 and len(json.loads(lines[0])["objects"]) == 6
    assert r["meta"]["t_sim_ms"] == 400 and r["meta"]["pose_source"] == "sidecar"
    assert r["meta"]["geo_quality"] == "metric"


class _NullStream:
    def push(self, img, k, drop=False) -> int:
        return 1

    def close(self) -> None:
        pass


def test_replay_feed_describes_itself_as_pseudo(tmp_path):
    """BACKLOG #7: a replay camera's sidecar says `geo_quality: pseudo` (its pose is display-only)."""
    import av
    from simd_helpers import small_basemap

    clip = tmp_path / "c.mp4"
    with av.open(str(clip), "w") as c:
        s = c.add_stream("mpeg4", rate=10)
        s.width, s.height, s.pix_fmt = 320, 240, "yuv420p"
        for p in [*s.encode(av.VideoFrame.from_ndarray(np.zeros((240, 320, 3), np.uint8),
                                                        format="bgr24")), *s.encode()]:
            c.mux(p)
    cam = CameraFeed(asset(mode="replay", clip=str(clip)), ORIGIN, video=True, host=None,
                     basemap=small_basemap, stream=_NullStream())
    r = cam.step(pose_fn(), [])
    cam.close()
    assert FrameMeta.model_validate(r["meta"]).geo_quality == "pseudo"
    assert r["meta_true"]["geo_quality"] == "pseudo"


def test_sidecar_goes_out_on_5700_plus_i():
    from edith_common.ports import port

    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", port("frame_meta", 0)))
    rx.settimeout(2)
    try:
        cam = CameraFeed(asset(), ORIGIN, video=False, host="127.0.0.1")
        cam.step(pose_fn(), [])
        assert json.loads(rx.recv(65535))["frame_id"] == 0
        cam.close()
    finally:
        rx.close()


def test_tap_parses_pose_and_interpolates():
    enc = mavlink.MAVLink(None, srcSystem=1)
    tap = MavTap(0, bind=False)
    for t, n_e7, yaw in ((1.0, 400700000, 0.5), (2.0, 400700100, 0.7)):
        att = enc.attitude_encode(0, 0.0, 0.0, yaw, 0, 0, 0).pack(enc)
        gpi = enc.global_position_int_encode(0, n_e7, -886300000, 270000, 60000, 0, 0, 0, 0).pack(enc)
        tap.feed(att + gpi, t)
    pa = tap.pose_at()
    p = pa(1.5)
    assert math.isclose(p.lat, 40.070005, abs_tol=1e-7) and p.rel_alt_m == 60.0
    assert math.isclose(p.yaw_deg, math.degrees(0.6), abs_tol=1e-6) and p.alt_msl_m == 270.0
    h = PoseHistory()
    assert not h


def test_daemon_wiring_writes_truth_gt_dets_and_sdp(tmp_path):
    from pathlib import Path

    from edith_common.clock import ScaledClock
    from edith_sim.scenario.model import load_scenario
    from edith_sim.simd.__main__ import build_feeds, world_fn

    sc = load_scenario(Path(__file__).parents[3] / "scenarios" / "demo_vignette.yaml")
    clock = ScaledClock(0, 4.0)
    feeds = build_feeds(sc, tmp_path, False, clock, "127.0.0.1", "gt")
    w = world_fn(sc)
    names = {o.entity_id for o in w(0)}
    assert {e.id for e in sc.entities} | {p.uid or p.callsign for p in sc.teammates} == names
    for f in feeds:
        for _ in range(3):
            f.step(pose_fn(), w(f.next_k / f.fps))
        f.gt.pump(10**12)
        f.close()
    for f in feeds:
        assert len((tmp_path / f"frame_truth_{f.i}.jsonl").read_text().splitlines()) == 3
        assert (tmp_path / f"gt_dets_{f.i}.jsonl").exists()
    feeds_on = build_feeds(sc, tmp_path / "on", True, clock, "127.0.0.1", "gt")
    for f in feeds_on:
        assert f.stride == 3
        f.close()
    assert (tmp_path / "on" / "sdp" / "drone1.sdp").read_text().startswith("v=0")
