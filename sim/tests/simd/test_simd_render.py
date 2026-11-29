"""D7 render acceptance: procedural-basemap golden with GT boxes, 720p ≥25 fps single-thread
(slow), ``video: off`` renders nothing and opens no basemap, replay skeleton, NAIP georef."""

from __future__ import annotations

import os
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
from edith_common.geo import to_mgrs
from edith_sim.simd import basemap as bmod
from edith_sim.simd import camera as camera_mod
from edith_sim.simd.camera import CameraFeed
from edith_sim.simd.geometry import View, intrinsics
from edith_sim.simd.naip import ll_to_utm
from edith_sim.simd.render import Renderer, truth_objects
from edith_sim.simd.sprites import sprites
from simd_helpers import ORIGIN, asset, pose_fn, small_basemap, world

GOLDEN = Path(__file__).parent / "goldens" / "procedural_gt_640x360.png"


def _view(w, h):
    return View.from_pose(pose_fn()(0.0), ORIGIN, "stabilized", -60.0, 0.0, intrinsics(w, h, 70), w, h)


def test_six_sprites_and_truth_boxes():
    assert set(sprites()) == {"person", "soldier", "sedan", "pickup", "deer", "cow"}
    seen = truth_objects(_view(640, 360), world(), 400.0)
    assert {s.obj.entity_id for s in seen} == {o.entity_id for o in world()}
    for s in seen:
        x0, y0, x1, y1 = s.bbox
        assert 0 <= x0 < x1 <= 640 and 0 <= y0 < y1 <= 360 and s.visible_frac == 1.0


def test_golden_snapshot_procedural_with_gt_boxes():
    v = _view(640, 360)
    img = Renderer(640, 360, small_basemap, seed=0, noise_sigma=0).render(
        v, truth_objects(v, world(), 400.0), boxes=True)
    if os.environ.get("EDITH_UPDATE_GOLDENS") or not GOLDEN.exists():
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(GOLDEN), img, [cv2.IMWRITE_PNG_COMPRESSION, 9])
        if not os.environ.get("EDITH_UPDATE_GOLDENS"):
            pytest.fail(f"golden was missing; wrote {GOLDEN}")
    gold = cv2.imread(str(GOLDEN), cv2.IMREAD_COLOR)
    d = np.abs(img.astype(int) - gold.astype(int)).max(axis=2)
    assert d.mean() <= 1.0 and (d > 24).mean() <= 0.005, (d.mean(), (d > 24).mean())
    # the GT boxes are drawn in pure yellow; every truth object has its box in the golden
    for s in truth_objects(v, world(), 400.0):
        x0, y0 = (int(round(c)) for c in s.bbox[:2])
        assert tuple(gold[y0, x0]) == (0, 255, 255)


def test_video_off_renders_nothing_and_opens_no_basemap(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("basemap opened with video off")

    monkeypatch.setattr(bmod, "load_basemap", boom)
    monkeypatch.setattr(bmod, "procedural", boom)
    monkeypatch.setattr(camera_mod, "load_basemap", boom)
    off = CameraFeed(asset(), ORIGIN, video=False, host=None, basemap=boom)
    on = CameraFeed(asset(), ORIGIN, video=True, host=None, basemap=small_basemap,
                    stream=_NullStream())
    pa = pose_fn(vn=3.0)
    for _ in range(12):
        r_off, r_on = off.step(pa, world()), on.step(pa, world())
        assert "img" not in r_off and r_off["meta"]["video"] == "off"
        assert r_off["truth"] == r_on["truth"]          # FrameTruth is analytic either way
    assert off.renderer is None and off.stream is None and off.stats["encoded"] == 0
    from edith_sim.scenario.model import load_scenario
    from edith_sim.simd.__main__ import resolve_video

    sc = load_scenario(Path(__file__).parents[3] / "scenarios" / "demo_vignette.yaml")
    assert resolve_video(None, sc, headless=True, detector="gt") is (sc.video == "on")
    assert resolve_video("off", sc, headless=False, detector="real") is False


class _NullStream:
    def push(self, img, frame_id, drop=False):
        return 0

    def close(self):
        pass


def test_load_basemap_falls_back_to_procedural(tmp_path):
    bm = bmod.load_basemap(ORIGIN, seed=1, root=tmp_path / "naip")
    assert bm.source == "procedural"


def test_utm_matches_mgrs():
    for lat, lon in ((40.07, -88.63), (40.0812, -88.6011), (40.05, -88.66)):
        m = to_mgrs(lat, lon, 5)          # e.g. 16TCK6100236799 → E 3·61002, N …36799
        E, N = ll_to_utm(lat, lon, 16)
        assert abs(E % 100000 - int(m[5:10])) <= 1.0
        assert abs(N % 100000 - int(m[10:15])) <= 1.0


def test_replay_skeleton_resizes(tmp_path):
    import av

    clip = tmp_path / "c.mp4"
    with av.open(str(clip), "w") as c:
        s = c.add_stream("mpeg4", rate=10)
        s.width, s.height, s.pix_fmt = 320, 240, "yuv420p"
        for i in range(4):
            f = av.VideoFrame.from_ndarray(np.full((240, 320, 3), i * 40, np.uint8), format="bgr24")
            for p in s.encode(f):
                c.mux(p)
        for p in s.encode():
            c.mux(p)
    from edith_sim.simd.replay import ReplayClip

    r = ReplayClip(clip)
    frames = [r.next_frame() for _ in range(6)]
    assert all(f.shape == (720, 1280, 3) for f in frames) and r.splices == 1


@pytest.mark.slow
def test_render_720p_25fps_single_thread():
    cv2.setNumThreads(1)
    bm = bmod.procedural(seed=0)                     # full 2.4 km procedural basemap
    r = Renderer(1280, 720, lambda: bm, seed=0)
    pa = pose_fn(vn=5.0)
    feed_view = [View.from_pose(pa(k / 10), ORIGIN, "stabilized", -60, 0, intrinsics(1280, 720, 70),
                                1280, 720) for k in range(60)]
    r.render(feed_view[0], [])
    t = time.perf_counter()
    for v in feed_view:
        r.render(v, truth_objects(v, world(), 400.0))
    fps = len(feed_view) / (time.perf_counter() - t)
    print(f"\nrender 720p single-thread: {fps:.1f} fps (load: basemap warp + 6 sprites + noise)")
    assert fps >= 25.0


def test_landed_camera_renders_quickly():
    """Regression: a drone on the ground (rel_alt 0) used to hang warpPerspective."""
    v = View.from_pose(pose_fn(rel=0.0)(0.0), ORIGIN, "stabilized", -60.0, 0.0,
                       intrinsics(320, 180, 70), 320, 180)
    t = time.perf_counter()
    img = Renderer(320, 180, small_basemap, noise_sigma=0).render(v, [])
    assert img.shape == (180, 320, 3) and time.perf_counter() - t < 2.0
