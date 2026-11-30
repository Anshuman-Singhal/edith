"""Perception wiring (D8 ⇄ D3a/D6; docs/walkthroughs/perception.md).

Per feed: `FrameSource(bind=True)` takes the FrameMeta sidecar (5700+i; RTP 5600+i when video
is on). Detections come from `OffloadDetector` on 5800+i (gt_detector / P3 offload; the
default) or, with `detector="yolox"`, from tiled YOLOX-Tiny on the decoded frames in a worker
thread (`perception.detector.FrameDetector`). Each batch is joined to its FrameMeta by
`frame_id` (a bare `[]` goes to the newest FrameMeta), gated in frame order by
`scheduler.due` on the frame's capture time (so decimation does not depend on the poll rate or
`--speed`, R2-2), and run through `Perception.process` — empty batches too, so misses and the
coast cap run (L31). `Perception.expire` runs every loop: a feed silent for 5 s loses its
tracks. For every returned track:

- the world keeps the `Track` model, with the operator's own status (watched / marked /
  dismissed from `feedback.*`) applied over perception's (PER-8); the eventlog gets
  `track.update{track_id, det_ids}` (C87);
- TAK `publish_track` only for metric tracks that are CoT-eligible, plus the losses, friend
  associations and dismissals of tracks it already published (PER-9). A track not yet
  published is held back while it sits in a DISMISS disc (`AlertEngine.suppressed`, C99);
- alerts: an alert-eligible track is offered to the AlertEngine on its first eligible update
  and re-offered on every later update while its alert is live (position, range, closing and
  recency stay current, so the dismiss disc is centred where the operator dismissed it) or
  while it is dismissed (the engine decides escalation and ≥30 % closure), and whenever its
  tier escalates: a CAUTION contact that closes inside 150 m becomes the `contact_close`
  WARNING with the same alert id (PER-3), which also invalidates any open card
  (`SafetyCore.on_warning`). The engine is the one owner of DISMISS suppression (L31). An
  alert is withdrawn when its track is lost (unless WATCHed or MARKed) or becomes
  friend-associated (I8, PER-2);
- the safety `InvariantMonitor` is fed every track, alert and published CoT, so I6/I8 are
  checked at runtime.

With video on, `world.feeds` holds one `FeedView` per decoded feed (boxes: confirmed metric
tracks reprojected through the newest FrameMeta, C56), and the feed the HUD shows in its inset
is streamed to the glasses as `video.down/<asset>` JPEG at ≤10 fps (plus one `video.crop`).

Friendly PLIs (teammates + self) and TAK link state feed friendly association; PTT state and
asset task state feed the scheduler (1 Hz cap while PTT is down, 4 Hz while tasked:
`hud.world_view.task_active`, with the proposal's steps from `HudBridge.task_steps`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
import uuid

from edith_common.geo import bearing_deg, range_m
from edith_common.models import Alert, AlertRef, AlertSignals, Track

from edith_companion.alerts import row2
from edith_companion.alerts.ranker import TIER_RANK, score
from edith_companion.hud.world_view import BoxView, FeedView, task_active
from edith_companion.perception.frame_source import FrameSource
from edith_companion.perception.geo import intrinsics_from_meta, latlon_to_enu, pose_from_meta
from edith_companion.perception.inset import (
    encode_crop,
    encode_inset,
    frame_norm_to_inset_norm,
    reproject_box,
)
from edith_companion.perception.offload import OffloadDetector
from edith_companion.perception.pipeline import (
    FORGET_MS,
    FeedConfig,
    Perception,
    alert_eligible,
    cot_eligible,
    frame_ms,
    to_wire,
)

__all__ = ["PerceptionLoop", "track_alert"]

log = logging.getLogger("edith.perception.wiring")
CLOSE_M = 150.0
ALERT_TTL_MS = 10 * 60_000
CLASS_W = {"person": 1.0, "vehicle": 0.8}
CLOSING_FULL_MPS = 10.0      # closing signal 1.0 at ≥10 m/s toward the operator
RECENCY_MS = 8_000           # recency 1.0 at a fresh hit, 0 at the coast cap (L31)
INSET_FPS = 10.0
HUMAN_STATUS = {"watch": "watched", "mark": "marked", "dismiss": "dismissed"}


def track_alert(t: Track, op_lat: float, op_lon: float, now_ms: int, src: str) -> Alert:
    rng = range_m(op_lat, op_lon, t.geo.lat, t.geo.lon)
    brg = bearing_deg(op_lat, op_lon, t.geo.lat, t.geo.lon)
    close = rng < CLOSE_M and t.geo_quality == "metric"
    closing = 0.0
    if t.geo_quality == "metric":     # pseudo velocities are px/s
        b = math.radians(brg)
        v_in = -(t.vel.e_mps * math.sin(b) + t.vel.n_mps * math.cos(b))
        closing = min(max(v_in / CLOSING_FULL_MPS, 0.0), 1.0)
    recency = min(max(1.0 - (now_ms - t.last_seen_ms) / RECENCY_MS, 0.0), 1.0)
    sig = AlertSignals(conf=t.conf, novelty=float(t.novelty), proximity=max(0.0, 1 - rng / 1000),
                       closing=round(closing, 4), recency=round(recency, 4),
                       class_w=CLASS_W.get(t.cls, 0.0), aoi=0.0)
    return Alert(alert_id=f"al-{uuid.uuid4().hex[:10]}", tier="warning" if close else "caution",
                 score=score(sig), kind="contact_close" if close else "new_contact",
                 label=t.cls.upper(), ref=AlertRef(track_id=t.track_id),
                 bearing_deg=round(brg, 1) % 360,
                 range_m=round(rng, 1), ce_m=t.geo.ce_m,
                 row2=row2.contact(src, t.affiliation_src, t.affiliation,
                                   max(0.0, (now_ms - t.first_seen_ms) / 1000)),
                 actions=["watch", "mark", "dismiss"], gesture_dismiss=not close, signals=sig,
                 created_ms=now_ms, expires_ms=now_ms + ALERT_TTL_MS)


class PerceptionLoop:
    def __init__(self, comp, origin, fps: float = 10.0, detector: str | None = None,
                 frame_detector=None) -> None:
        self.c = comp
        self.p = Perception(origin, comp.cfg.companion_id)
        self.fs: dict[str, FrameSource] = {}
        self.od: dict[str, OffloadDetector] = {}
        self.pending: dict[str, list[tuple[int | None, list[dict]]]] = {}
        self.alerted: dict[str, str] = {}          # track_id -> tier of its last alert
        self.human: dict[str, str] = {}            # track_id -> watched | marked | dismissed
        self.published: set[str] = set()           # tracks forwarded to TAK as contacts
        self.stats = {"batches": 0, "processed": 0, "tracks": 0, "alerts": 0, "no_meta": 0,
                      "detector_errors": 0}
        mode = detector or getattr(comp.cfg, "detector", "offload")
        self.fd = frame_detector
        if mode == "yolox" and self.fd is None:
            from edith_companion.perception.detector import FrameDetector, load_companion_detector

            self.fd = FrameDetector(load_companion_detector(), comp.clock.now_ms)
        self._submitted: dict[str, int] = {}       # asset -> frame_id last sent to the detector
        self._video: dict[str, tuple[int, float]] = {}   # asset -> (frame_id, wall s) streamed
        self._crops: set[str] = set()
        self._seq = 0
        for a in comp.cfg.assets:
            self.p.add_feed(FeedConfig(a.asset_id, "metric", a.instance))
            self.fs[a.asset_id] = FrameSource(a.asset_id, a.instance, fps, bind=True)
            self.od[a.asset_id] = OffloadDetector(a.instance)
            self.pending[a.asset_id] = []
        bus = comp.bus
        bus.subscribe("glasses.input.event", self._on_input)
        bus.subscribe("feedback.*", self._on_feedback)
        bus.subscribe("asset.state", self._on_asset)
        bus.subscribe("tak.link", lambda _t, m: self.p.on_tak_status(m["state"], m["t_ms"]))
        bus.subscribe("tak.teammate", lambda _t, tp: self.p.on_teammate(tp.model_dump()))
        self._task: asyncio.Task | None = None

    # ------------------------------------------------------------------ inputs
    def _on_feedback(self, _t: str, fb) -> None:
        tid = getattr(fb, "track_id", None)
        if tid is None:
            return
        if fb.verb in HUMAN_STATUS:
            self.human[tid] = HUMAN_STATUS[fb.verb]
        elif fb.verb == "undo_dismiss" and self.human.get(tid) == "dismissed":
            del self.human[tid]

    def _on_input(self, _t: str, r: dict) -> None:
        k = r["body"].kind
        if k in ("ptt_down", "bt_ptt_down"):
            self.p.on_ptt(True)
        elif k in ("ptt_up", "bt_ptt_up"):
            self.p.on_ptt(False)

    def _on_asset(self, _t: str, st) -> None:
        if st.asset_id in self.fs:   # PER-14: 4 Hz while the drone runs a confirmed task
            steps = getattr(self.c.gateway.projector, "task_steps", {})
            tasked = task_active(st.task, steps.get(st.task.proposal_id))
            self.p.scheduler.set_tasked(st.asset_id, tasked, self.c.clock.now_ms())

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._run(), name="perception")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        for f in self.fs.values():
            f.close()
        for o in self.od.values():
            o.close()
        if self.fd is not None:
            self.fd.close()

    async def _run(self) -> None:
        last_self = 0
        while True:
            now = self.c.clock.now_ms()
            if now - last_self > 2000:  # self PLI for friendly association (C98)
                last_self = now
                op = self.c.world.operator
                self.p.on_teammate({"uid": "self", "pos": {"lat": op.lat, "lon": op.lon},
                                    "course_deg": 0.0, "speed_mps": 0.0, "ts_ms": now})
            try:
                self.tick(now)
                for header, payload in self.video_frames(now):
                    await self.c.gateway.send_binary(header, payload)
            except Exception:  # noqa: BLE001
                log.exception("perception tick failed")
            await asyncio.sleep(0.05)

    def tick(self, now: int) -> None:
        """One loop iteration: poll every feed, expire silent feeds, refresh the inset feeds."""
        for aid in self.fs:
            try:
                self._poll(aid, now)
            except Exception:  # noqa: BLE001
                log.exception("perception tick failed for %s", aid)
        for td in self.p.expire(now):
            self._on_track(td, now)
        self._prune(now)
        self._update_feeds(now)

    # ------------------------------------------------------------------ detections
    def _poll(self, aid: str, now: int) -> None:
        fs = self.fs[aid]
        fs.poll()
        if self.fd is not None:
            self._poll_frames(aid, fs, now)
        got = self.od[aid].poll()
        self.stats["batches"] += len(got)
        newest = next(reversed(fs.sync.metas), None)
        q = self.pending[aid] + [(newest if fid is None else fid, dets) for fid, dets in got]
        keep, ready = [], []
        for fid, dets in q:
            meta = fs.sync.metas.get(fid) if fid is not None else None
            (ready if meta is not None else keep).append((fid, meta, dets))
        self.stats["no_meta"] = len(keep)
        self.pending[aid] = [(fid, dets) for fid, _m, dets in keep][-20:]
        for _fid, meta, dets in sorted(ready, key=lambda r: r[0]):
            if self.p.scheduler.due(aid, frame_ms(meta)):   # on frame time (R2-2)
                self._process(aid, meta, dets, now)

    def _poll_frames(self, aid: str, fs: FrameSource, now: int) -> None:
        n_err = self.fd.errors
        for meta, dets in self.fd.poll(aid):
            self.stats["batches"] += 1
            self._process(aid, meta, dets, now)
        if self.fd.errors > n_err:
            self._detector_failed(aid, now)
        f = fs.latest
        if f is None or f.meta is None or self.fd.busy(aid) or \
                self._submitted.get(aid) == f.frame_id:
            return
        if self.p.scheduler.due(aid, frame_ms(f.meta)):   # the scheduler gates inference
            self._submitted[aid] = f.frame_id
            self.fd.submit(aid, f.image, f.meta)

    def _detector_failed(self, aid: str, now: int) -> None:
        """R2-5: YOLOX failed on a frame (FrameDetector logs it). Counted in the stats
        (`/healthz`); `perception.error` on the first failure, every 100th and when a streak
        reaches `ERROR_TOAST_AFTER`, which also raises a WARNING toast on the HUD."""
        from edith_companion.perception.detector import ERROR_LOG_EVERY, ERROR_TOAST_AFTER

        fd, w = self.fd, self.c.world
        self.stats["detector_errors"] = fd.errors
        toast = fd.streak == ERROR_TOAST_AFTER
        if fd.errors == 1 or fd.errors % ERROR_LOG_EVERY == 0 or toast:
            self.c.bus.publish("perception.error", {"asset_id": aid, "n": fd.errors,
                                                    "streak": fd.streak, "error": fd.last_error})
        if toast:
            a = w.assets.get(aid)
            w.toast = {"text": f"{a.chip if a else aid} DETECTOR FAULT · NO DETECTIONS",
                       "tier": "warning", "until_in_ms": 5_000}
            w.toast_until_ms = now + 5_000
            w.changed()

    def _process(self, aid: str, meta: dict, dets: list[dict], now: int) -> None:
        self.stats["processed"] += 1
        for t in self.p.process(aid, meta, dets):
            self._on_track(t, now)

    # ------------------------------------------------------------------ tracks
    def _monitor(self, kind: str, body) -> None:
        mon = getattr(self.c.safety, "monitor", None)
        if mon is not None:
            mon.feed(kind, body)

    def _on_track(self, td: dict, now: int) -> None:
        c = self.c
        try:
            t = Track.model_validate(to_wire(td))
        except Exception:  # noqa: BLE001
            log.exception("invalid track from perception")
            return
        tid = t.track_id
        if t.status != "lost" and tid in self.human:
            t = t.model_copy(update={"status": self.human[tid]})
        self.stats["tracks"] += 1
        if not td.get("_no_pose"):            # a pose-less pseudo track has no position
            c.world.tracks[tid] = t
        c.bus.publish("track.update", {"track_id": tid, "det_ids": list(t.det_ids),
                                       "status": t.status, "cls": t.cls,
                                       "assoc_friend_uid": t.assoc_friend_uid})
        self._monitor("track", t)
        engine = c.modules.get("alerts")
        self._publish_cot(t, td, engine, now)
        bridge = c.gateway.projector
        if t.status == "lost" or t.assoc_friend_uid:
            keep = t.status == "lost" and self.human.get(tid) in ("watched", "marked")
            if tid in self.alerted and engine is not None and not keep:
                try:                                   # an alert never outlives its track (I8)
                    bridge.apply(engine.clear(AlertRef(track_id=tid), now))
                except Exception as e:  # noqa: BLE001 - logged and published (RUN-13)
                    log.exception("alert clear for %s failed", tid)
                    c.bus.publish("wiring.error", {"call": "alerts.clear", "error": repr(e)[:300]})
                del self.alerted[tid]
            if t.status == "lost":
                for d in (self.alerted, self.human):
                    d.pop(tid, None)
                self.published.discard(tid)
            return
        if engine is None or not hasattr(bridge, "offer") or not alert_eligible(td):
            return
        self._offer(t, engine, bridge, now)

    def _publish_cot(self, t: Track, td: dict, engine, now: int) -> None:
        tak = self.c.modules.get("tak")
        if tak is None or t.geo_quality != "metric":   # pseudo positions are display-only
            return
        tid = t.track_id
        if tid not in self.published:
            if not cot_eligible(td) or t.status == "dismissed":
                return
            if engine is not None and engine.suppressed(t, now):
                return                                  # inside a DISMISS disc (C99)
            self.published.add(tid)
        elif not (cot_eligible(td) or t.status == "lost" or t.assoc_friend_uid):
            return
        try:
            res = tak.publish_track(t)
        except Exception:  # noqa: BLE001
            log.exception("TAK publish_track failed")
            return
        if res == "sent":
            self._monitor("cot", {"track_id": tid})

    def _offer(self, t: Track, engine, bridge, now: int) -> None:
        tid = t.track_id
        op = self.c.world.operator
        a = self.c.world.assets.get(t.source_assets[0]) if t.source_assets else None
        al = track_alert(t, op.lat, op.lon, now, a.callsign if a else "DRONE")
        prev = self.alerted.get(tid)
        if prev is not None and not (engine.has(al.ref) or self.human.get(tid) == "dismissed"
                                     or TIER_RANK[al.tier] > TIER_RANK[prev]):
            return            # its alert is done (marked, expired) and nothing escalated
        eff = bridge.offer(al, now, t)
        if eff.noop:
            return
        self.alerted[tid] = al.tier
        if eff.created:
            self.stats["alerts"] += 1
            if self.human.get(tid) == "dismissed":   # re-alerted past the suppression
                del self.human[tid]
        if eff.created or (prev is not None and TIER_RANK[al.tier] > TIER_RANK[prev]):
            self._monitor("alert", al.model_copy(update={"alert_id": eff.alert_id}))
            if al.tier == "warning" and self.c.safety is not None:
                try:                                   # never swallowed (RUN-13)
                    self.c.safety.core.on_warning(eff.alert_id)
                except Exception as e:  # noqa: BLE001
                    log.exception("on_warning(%s) failed", eff.alert_id)
                    self.c.bus.publish("wiring.error", {"call": "safety.on_warning",
                                                        "error": repr(e)[:300]})

    def _prune(self, now: int) -> None:
        tracks = self.c.world.tracks
        for tid in [k for k, v in tracks.items() if isinstance(v, Track) and v.status == "lost"
                    and v.last_seen_ms < now - FORGET_MS]:
            del tracks[tid]

    # ------------------------------------------------------------------ inset video
    def _update_feeds(self, now: int) -> None:
        feeds = []
        for aid, fs in self.fs.items():
            f = fs.latest
            if f is None or f.meta is None:
                continue
            w, h = int(f.meta.get("w", 1280)), int(f.meta.get("h", 720))
            boxes = tuple(BoxView(t.alias, t.cls, tuple(frame_norm_to_inset_norm(b, w, h)))
                          for t, b in self._boxes(aid, f.meta))
            feeds.append(FeedView(aid, max(0, now - int(f.meta.get("t_capture_ms", now))), boxes))
        if feeds or self.c.world.feeds:
            self.c.world.feeds = tuple(feeds)

    def _boxes(self, aid: str, meta: dict) -> list[tuple[Track, list[float]]]:
        """Confirmed metric tracks this feed sees, reprojected into its newest frame (C56):
        frame-normalised boxes."""
        try:
            pose, K = pose_from_meta(meta, self.p.origin), intrinsics_from_meta(meta)
        except (KeyError, TypeError, ValueError):
            return []
        out = []
        for t in self.c.world.tracks.values():
            if (not isinstance(t, Track) or aid not in t.source_assets or t.status in
                    ("new", "lost", "dismissed") or t.geo_quality != "metric"
                    or t.assoc_friend_uid):
                continue
            e, n = latlon_to_enu(t.geo.lat, t.geo.lon, self.p.origin)
            box = reproject_box(e, n, None, pose, K)
            if box is not None:
                x, y, bw, bh = box
                x0, y0 = max(x, 0.0), max(y, 0.0)
                out.append((t, [x0, y0, min(x + bw, 1.0) - x0, min(y + bh, 1.0) - y0]))
        return out

    def video_frames(self, now: int) -> list[tuple[dict, bytes]]:
        """JPEGs for the feed the HUD inset shows: `video.down/<asset>` at ≤10 fps and one
        `video.crop/<alert_id>` per alert (interfaces §3)."""
        st = getattr(self.c.gateway.projector, "last_state", None)
        inset = getattr(st, "inset", None)
        if inset is None or not inset.stream.startswith("video.down/"):
            return []
        aid = inset.stream.split("/", 1)[1]
        fs = self.fs.get(aid)
        f = fs.latest if fs is not None else None
        if f is None:
            return []
        night = st.mode == "night"
        out = []
        last = self._video.get(aid)
        wall = time.monotonic()
        if last is None or (last[0] != f.frame_id and wall - last[1] >= 1 / INSET_FPS):
            self._video[aid] = (f.frame_id, wall)
            out.append((self._hdr(inset.stream, now, 320, 240, f.frame_id),
                        encode_inset(f.image, night)))
        crop = inset.crop_stream
        if crop and crop not in self._crops and f.meta is not None:
            tid = getattr(self.c.world.alerts.get(crop.split("/", 1)[1]), "ref", None)
            tid = getattr(tid, "track_id", None)
            frame_box = next((b for t, b in self._boxes(aid, f.meta) if t.track_id == tid),
                             None)
            if frame_box is not None:
                self._crops.add(crop)
                out.append((self._hdr(crop, now, 96, 72, f.frame_id),
                            encode_crop(f.image, frame_box, night)))
        return out

    def _hdr(self, stream: str, now: int, w: int, h: int, fid: int) -> dict:
        self._seq += 1
        return {"stream": stream, "seq": self._seq, "ts_ms": now, "codec": "jpeg", "w": w,
                "h": h, "frame_id": fid}

