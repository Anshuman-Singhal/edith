"""``python -m edith_sim.simd`` / ``./edith sim simd``: the per-drone synthetic camera daemon.

Taps each vehicle's true pose on 14640+i, renders virtual frames on sim time (ScaledClock),
sends FrameMeta on 5700+i and RTP H.264 on 5600+i (video on), writes FrameTruth JSONL and SDP
files under the run dir, and drives gt_detector (UDP 5800+i) when ``--detector gt``.
"""

from __future__ import annotations

import argparse
import fnmatch
import sys
import time
from pathlib import Path

from edith_common.clock import ScaledClock

from edith_sim.mover import Mover
from edith_sim.scenario.model import Scenario, load_scenario
from edith_sim.simd.render import WorldObj
from edith_sim.simd.sprites import for_entity, sprites


def world_fn(sc: Scenario):
    mover = Mover(sc)
    tms = [(p.uid or p.callsign,
            sprites()[p.sprite] if p.sprite in sprites() and p.sprite != "person"
            else sprites()["soldier"]) for p in sc.teammates]
    ents = {e.id: e for e in sc.entities}

    def world(t: float) -> list[WorldObj]:
        out = [WorldObj(eid, ents[eid].cls, e, n, h, for_entity(ents[eid].cls, ents[eid].sprite))
               for eid, (e, n, h) in mover.entities(t).items()]
        for (uid, sp), (e, n, h) in zip(tms, mover.teammates(t).values(), strict=True):
            out.append(WorldObj(uid, "person", e, n, h, sp))
        return out

    return world


def resolve_video(cli: str | None, sc: Scenario, headless: bool, detector: str) -> bool:
    v = cli or sc.video
    if v == "auto":
        return not (headless and detector == "gt")
    return v == "on"


def build_feeds(sc: Scenario, run_dir: Path, video: bool, clock: ScaledClock, host: str,
                detector: str, offload: bool = False):
    """One CameraFeed per asset; `offload=True` renders + encodes in a child process per feed
    (`VideoProcess`), for a caller whose event loop must stay live: the supervisor."""
    from edith_sim.simd.camera import CameraFeed, VideoProcess
    from edith_sim.simd.rtp import write_sdp

    origin = sc.origin.to_origin()
    run_dir.mkdir(parents=True, exist_ok=True)
    feeds = []
    for a in sc.assets:
        gt = None
        if detector == "gt":
            from edith_sim.gt_detector import GtConfig, GtDetector

            gt = GtDetector(GtConfig.from_scenario(sc.gt_detector.model_dump(exclude_none=True)),
                            a.id, instance=a.instance, seed=sc.seed, origin=origin,
                            log_path=run_dir / f"gt_dets_{a.instance}.jsonl", send_host=host)
        f = CameraFeed(a, origin, video=video, speed=clock.speed, t0_ms=clock.t0_ns // 1_000_000,
                       run_dir=run_dir, seed=sc.seed, host=host, gt=gt,
                       video_proc=VideoProcess(sc, a.id, clock.speed, host,
                                               run_dir / f"simd_video_{a.instance}.log")
                       if video and offload else None)
        for ev in sc.events:
            if ev.jam and ev.t is not None and any(
                    fnmatch.fnmatchcase(f"video:{a.id}", ln) for ln in ev.jam.links):
                f.jam(ev.t, ev.jam.duration_s)
        if video:
            from edith_common.ports import port

            write_sdp(run_dir, a.instance, port("rtp_video", a.instance), f.fps)
        feeds.append(f)
    return feeds


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="edith sim simd")
    ap.add_argument("--scenario", required=True)
    ap.add_argument("--run-dir", default=None)
    ap.add_argument("--video", choices=["on", "off", "auto"], default=None)
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--detector", choices=["gt", "real"], default=None)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--duration", type=float, default=None, help="sim seconds (default: scenario)")
    a = ap.parse_args(argv)
    from edith_sim.simd.tap import MavTap

    sc = load_scenario(a.scenario)
    detector = a.detector or sc.detector
    video = resolve_video(a.video, sc, a.headless, detector)
    run_dir = Path(a.run_dir or f"runs/{time.strftime('%Y%m%d-%H%M%S')}")
    clock = ScaledClock.from_env()
    feeds = build_feeds(sc, run_dir, video, clock, a.host, detector)
    taps = [MavTap(f.i, a.host) for f in feeds]
    world = world_fn(sc)
    dur = a.duration or sc.duration_s
    print(f"simd: {len(feeds)} camera(s), video={'on' if video else 'off'}, "
          f"speed={clock.speed:g}, run_dir={run_dir}", file=sys.stderr)
    try:
        while True:
            t = (clock.now_ns() - clock.t0_ns) / 1e9
            if t > dur:
                break
            for f, tap in zip(feeds, taps, strict=True):
                tap.poll(t)
                pa = tap.pose_at()
                while f.due(t):
                    if pa is None:
                        f.next_k += 1
                        continue
                    f.step(pa, world(f.next_k / f.fps))
                if f.gt is not None:
                    f.gt.pump(clock.now_ms())
            time.sleep(0.003)
    except KeyboardInterrupt:
        pass
    finally:
        for f, tap in zip(feeds, taps, strict=True):
            f.close()
            tap.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
