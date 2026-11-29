"""D7 video acceptance: SEI frame sync with a mid-stream join (barcode-verified), the pts-anchor
fallback, the 15 fps wall cap, and byte-compatibility with the companion's FrameSource."""

from __future__ import annotations

import pytest
from edith_companion.perception import frame_source as fs
from edith_sim.simd.camera import WALL_CAP_FPS, CameraFeed, video_stride
from edith_sim.simd.render import read_barcode
from edith_sim.simd.rtp import VideoStream, build_sei_nal, sdp_text, split_annexb
from simd_helpers import ORIGIN, asset, pose_fn, small_basemap, world


def _run(n_frames: int, fps: float = 10.0, speed: float = 1.0):
    """Run a camera in-process; returns [(frame_id, meta, [rtp packets])] in send order."""
    a = asset(fps=fps)
    st = video_stride(fps, speed)
    stream = VideoStream(a.camera.w, a.camera.h, fps, fps / st, dest=None)
    cam = CameraFeed(a, ORIGIN, video=True, speed=speed, host=None, basemap=small_basemap,
                     barcode=True, stream=stream)
    pa = pose_fn(vn=4.0)
    out = []
    for _ in range(n_frames):
        k = cam.next_k
        before = len(stream.sink)
        r = cam.step(pa, world())
        out.append((k, r["meta"], stream.sink[before:]))
    return out, cam


def _receive(seq, join_at_pkt: int, strip_sei: bool = False, fps: float = 10.0):
    src = fs.FrameSource("drone1", fps=fps)
    frames = []
    n = 0
    for _k, meta, pkts in seq:
        if n + len(pkts) > join_at_pkt:
            src.push_meta(meta)
        for p in pkts:
            n += 1
            if n <= join_at_pkt:
                continue
            if strip_sei and len(p) > 12 and (p[12] & 0x1F) == 6:
                continue
            frames += src.push_rtp(p)
    return src, frames


@pytest.fixture(scope="module")
def stream90():
    return _run(90)


def test_sei_matches_companion_helper():
    for fid in (0, 1, 255, 0x0000000100000003, 2**63 + 7):
        assert build_sei_nal(fid) == fs.build_sei_nal(fid)
        assert fs.parse_sei_frame_id(build_sei_nal(fid)) == fid


def test_mid_stream_join_matches_99pct_by_sei(stream90):
    seq, cam = stream90
    total = sum(len(p) for _, _, p in seq)
    join = total // 3 + 5                       # lands inside an access unit
    src, frames = _receive(seq, join)
    assert len(frames) >= 50                     # decodes from the next IDR (keyint 1 s)
    ok = sum(1 for f in frames if f.via == "sei" and f.meta is not None
             and f.meta["frame_id"] == f.frame_id == read_barcode(f.image))
    assert ok / len(frames) >= 0.99, (ok, len(frames))
    # every frame after the first decoded one arrived (no decode gaps)
    ids = [f.frame_id for f in frames]
    assert ids == list(range(ids[0], ids[0] + len(ids)))
    assert cam.stats["encoded"] == 90


def test_pts_anchor_fallback_without_sei(stream90):
    seq, _ = stream90
    total = sum(len(p) for _, _, p in seq)
    src, frames = _receive(seq, total // 2 + 3, strip_sei=True)
    assert frames and all(f.via == "pts" for f in frames)
    ok = sum(1 for f in frames if f.frame_id == read_barcode(f.image) and f.meta is not None
             and f.meta["frame_id"] == f.frame_id)
    assert ok / len(frames) >= 0.99, (ok, len(frames))


@pytest.mark.parametrize("fps,speed", [(10, 1), (10, 4), (30, 1), (15, 2), (10, 0.5)])
def test_wall_cap_15fps(fps, speed):
    st = video_stride(fps, speed)
    assert fps / st * speed <= WALL_CAP_FPS + 1e-9
    assert st == 1 or fps / (st - 1) * speed > WALL_CAP_FPS  # smallest stride that fits


def test_speed4_encoder_emits_le_15fps_wall():
    seq, cam = _run(60, fps=10.0, speed=4.0)
    assert cam.stride == 3
    aus = sorted({int.from_bytes(p[4:8], "big") for _, _, pk in seq for p in pk})
    sim_s = 60 / 10.0
    wall_fps = len(aus) / (sim_s / 4.0)
    assert cam.stats["encoded"] == len(aus) == 20
    assert wall_fps <= WALL_CAP_FPS, wall_fps
    # sidecars still go out for every virtual frame; decimated AUs still sync by SEI + pts
    assert len(seq) == 60
    src, frames = _receive(seq, 0)
    assert [f.frame_id for f in frames] == list(range(0, 60, 3))
    assert all(read_barcode(f.image) == f.frame_id for f in frames)


def test_annexb_split_and_sdp():
    nals = split_annexb(b"\x00\x00\x00\x01\x67AB\x00\x00\x01\x68C\x00\x00\x00\x01\x65DEF")
    assert nals == [b"\x67AB", b"\x68C", b"\x65DEF"]
    sdp = sdp_text("drone0", 5600, 10)
    assert "m=video 5600 RTP/AVP 96" in sdp and "H264/90000" in sdp
