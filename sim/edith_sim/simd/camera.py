"""One synthetic camera (sim spec §4, C57, C59, C60, C93, C96).

Per virtual frame k (sim time ``k / fps``) a ``CameraFeed``:
1. computes FrameTruth analytically from the *true* pose (no pixels);
2. builds the true FrameMeta (for gt_detector) and the sidecar FrameMeta whose ``pose_est`` =
   true pose sampled at ``t − skew`` + nav noise; σ_alt also hits ``alt_*`` and ``rel_alt_m``,
   σ_rp the stabilized gimbal horizon reference (``gimbal.pitch_deg``);
3. appends FrameTruth to ``frame_truth_<i>.jsonl``, hands (truth, true meta) to gt_detector,
   sends the sidecar on UDP 5700+i;
4. with video on, renders + encodes every ``stride``-th frame so the encoder emits ≤15 fps of
   wall time (``stride = ceil(fps·speed / 15)``) and drops packets inside ``video:`` jam windows.
With video off nothing is rendered and no basemap is opened.
"""

from __future__ import annotations

import json
import math
import random
import socket
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import yaml
from edith_common.geo import Origin, wrap360

from edith_sim.scenario.model import Asset
from edith_sim.simd.basemap import Basemap, load_basemap
from edith_sim.simd.geometry import Pose, View, intrinsics
from edith_sim.simd.render import Renderer, WorldObj, truth_objects, truth_records

WALL_CAP_FPS = 15.0
NAV_NOISE_PROFILE = Path(__file__).resolve().parents[2] / "profiles" / "nav_noise.yaml"


@dataclass(frozen=True)
class NavNoise:
    sigma_rp_deg: float = 1.0
    sigma_yaw_deg: float = 3.0
    sigma_alt_m: float = 1.5
    skew_ms_max: float = 50.0

    @classmethod
    def from_profile(cls, path: Path = NAV_NOISE_PROFILE) -> NavNoise:
        d = yaml.safe_load(Path(path).read_text()) or {}
        return cls(**{k: float(v) for k, v in d.items() if k in cls.__dataclass_fields__})

    def sample(self, rng: random.Random) -> dict[str, float]:
        g = rng.gauss
        return {"roll": g(0, self.sigma_rp_deg), "pitch": g(0, self.sigma_rp_deg),
                "yaw": g(0, self.sigma_yaw_deg), "alt": g(0, self.sigma_alt_m),
                "gimbal_pitch": g(0, self.sigma_rp_deg),
                "skew_ms": rng.uniform(0, self.skew_ms_max)}


def video_stride(fps: float, speed: float, cap: float = WALL_CAP_FPS) -> int:
    return max(1, math.ceil(fps * speed / cap - 1e-9))


class CameraFeed:
    def __init__(self, asset: Asset, origin: Origin, *, video: bool, speed: float = 1.0,
                 t0_ms: int = 0, run_dir: Path | None = None, seed: int = 0,
                 nav: NavNoise | None = None, host: str | None = "127.0.0.1",
                 basemap: Callable[[], Basemap] | None = None, gt=None, barcode: bool = False,
                 noise_sigma: float = 3.0, stream=None):
        from edith_common.ports import port

        self.asset, self.origin, self.cam = asset, origin, asset.camera
        self.i = asset.instance
        self.video = video
        self.fps = self.cam.fps
        self.t0_ms = t0_ms
        self.K = intrinsics(self.cam.w, self.cam.h, self.cam.hfov)
        self.nav = nav or NavNoise.from_profile()
        self.rng = random.Random(f"{seed}:{asset.id}:nav")
        self.stride = video_stride(self.fps, speed)
        self.gt = gt
        self.barcode = barcode
        self.jams: list[tuple[float, float]] = []
        self.next_k = 0
        self.stats = {"frames": 0, "encoded": 0, "dropped": 0, "packets": 0}
        self._truth_fh = None
        if run_dir is not None:
            p = Path(run_dir) / f"frame_truth_{self.i}.jsonl"
            p.parent.mkdir(parents=True, exist_ok=True)
            self._truth_fh = p.open("a", buffering=1)
        self._meta_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM) if host else None
        self._meta_dest = (host, port("frame_meta", self.i)) if host else None
        self.renderer: Renderer | None = None
        self.stream = stream
        self._replay = None
        if video and self.cam.mode == "replay" and self.cam.clip:
            from edith_sim.simd.replay import ReplayClip

            self._replay = ReplayClip(self.cam.clip, self.cam.w, self.cam.h)
        if video:
            bm = basemap or (lambda: load_basemap(origin, seed))
            self.renderer = Renderer(self.cam.w, self.cam.h, bm, seed, noise_sigma)
            if stream is None:
                from edith_sim.simd.rtp import VideoStream

                dest = (host, port("rtp_video", self.i)) if host else None
                self.stream = VideoStream(self.cam.w, self.cam.h, self.fps,
                                          self.fps / self.stride, dest)

    # ------------------------------------------------------------------ helpers
    def jam(self, t_s: float, duration_s: float) -> None:
        self.jams.append((t_s, t_s + duration_s))

    def jammed(self, t: float) -> bool:
        return any(a <= t < b for a, b in self.jams)

    def view(self, pose: Pose, g_pitch: float | None = None) -> View:
        return View.from_pose(pose, self.origin, self.cam.gimbal,
                              self.cam.pitch if g_pitch is None else g_pitch, 0.0,
                              self.K, self.cam.w, self.cam.h)

    def _meta(self, k: int, t: float, pose: Pose, g_pitch: float) -> dict:
        return {
            "frame_id": k, "t_capture_ms": self.t0_ms + round(t * 1000), "t_sim_ms": round(t * 1000),
            "asset_id": self.asset.id,
            "pose_est": {"lat": pose.lat, "lon": pose.lon, "alt_msl_m": round(pose.alt_msl_m, 3),
                         "alt_agl_m": round(pose.rel_alt_m, 3), "roll_deg": round(pose.roll_deg, 4),
                         "pitch_deg": round(pose.pitch_deg, 4), "yaw_deg": wrap360(round(pose.yaw_deg, 4))},
            "rel_alt_m": round(pose.rel_alt_m, 3),
            "gimbal": {"mode": self.cam.gimbal, "pitch_deg": round(g_pitch, 4), "yaw_deg": 0.0},
            "K": {k2: round(v, 3) for k2, v in self.K.items()}, "w": self.cam.w, "h": self.cam.h,
            "pose_source": "sidecar", "video": "on" if self.video else "off",
            "geo_quality": "pseudo" if self._replay is not None else "metric"}

    def noisy(self, pose_at: Callable[[float], Pose], t: float) -> tuple[Pose, float]:
        nz = self.nav.sample(self.rng)
        p = pose_at(t - nz["skew_ms"] / 1000.0)
        est = Pose(t, p.lat, p.lon, p.alt_msl_m + nz["alt"], p.rel_alt_m + nz["alt"],
                   p.roll_deg + nz["roll"], p.pitch_deg + nz["pitch"], p.yaw_deg + nz["yaw"])
        g = self.cam.pitch + (nz["gimbal_pitch"] if self.cam.gimbal == "stabilized" else 0.0)
        return est, g

    # ------------------------------------------------------------------ per frame
    def due(self, t_sim: float) -> bool:
        return self.next_k / self.fps <= t_sim + 1e-9

    def step(self, pose_at: Callable[[float], Pose], world: list[WorldObj]) -> dict:
        """Produce virtual frame ``next_k``; returns {meta, meta_true, truth, img?}."""
        k = self.next_k
        self.next_k += 1
        t = k / self.fps
        pose = pose_at(t)
        view = self.view(pose)
        seen = truth_objects(view, world, self.cam.max_range_m)
        truth = {"frame_id": k, "t_sim_ms": round(t * 1000), "asset_id": self.asset.id,
                 "objects": truth_records(seen, self.cam.w, self.cam.h, self.origin)}
        meta_true = self._meta(k, t, pose, self.cam.pitch)
        est, g = self.noisy(pose_at, t)
        meta = self._meta(k, t, est, g)
        now_ms = self.t0_ms + round(t * 1000)
        if self._truth_fh:
            self._truth_fh.write(json.dumps(truth, separators=(",", ":")) + "\n")
        if self.gt is not None:
            self.gt.on_frame(truth, meta_true, now_ms)
        if self._meta_sock is not None:
            self._meta_sock.sendto(json.dumps(meta, separators=(",", ":")).encode(), self._meta_dest)
        self.stats["frames"] += 1
        out = {"meta": meta, "meta_true": meta_true, "truth": truth}
        if self.video and k % self.stride == 0:
            img = self._replay.next_frame() if self._replay else None
            if img is None:
                img = self.renderer.render(view, seen, barcode_id=k if self.barcode else None)
            drop = self.jammed(t)
            n = self.stream.push(img, k, drop=drop)
            self.stats["encoded"] += 1
            self.stats["dropped"] += int(drop)
            self.stats["packets"] += n
            out["img"] = img
        return out

    def close(self) -> None:
        if self._truth_fh:
            self._truth_fh.close()
        if self._meta_sock:
            self._meta_sock.close()
        if self.stream is not None:
            self.stream.close()
        if self.gt is not None and hasattr(self.gt, "close"):
            self.gt.close()
