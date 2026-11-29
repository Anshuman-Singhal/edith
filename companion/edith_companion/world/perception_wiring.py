"""Perception wiring (WS-E D8 ⇄ D3a/D6; docs/requests/e.md).

Per feed: `FrameSource(bind=True)` takes the FrameMeta sidecar (5700+i; RTP 5600+i when video
is on) and `OffloadDetector` takes `[Detection]` on 5800+i (gt_detector / P3 offload). Each
detection batch is joined to its FrameMeta by `frame_id`, gated by `scheduler.due`, and run
through `Perception.process`. For every returned track:

- the world keeps the `Track` model; the eventlog gets `track.update{track_id, det_ids}` (C87);
- TAK `publish_track` (the TAK service applies its own gates: unconfirmed, friend, disc);
- an `alert_eligible` track not under a DISMISS suppression and not yet alerted becomes one
  `new_contact` CAUTION (or `contact_close` WARNING inside 150 m, metric only) offered to the
  AlertEngine; a WARNING also invalidates any open card (`SafetyCore.on_warning`).

Friendly PLIs (teammates + self) and TAK link state feed friendly association; PTT state feeds
the scheduler (1 Hz cap while PTT is down).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid

from edith_common.geo import bearing_deg, range_m
from edith_common.models import Alert, AlertRef, AlertSignals, Track

from edith_companion.alerts import row2
from edith_companion.alerts.ranker import score
from edith_companion.perception.frame_source import FrameSource
from edith_companion.perception.offload import OffloadDetector
from edith_companion.perception.pipeline import (
    FeedConfig,
    Perception,
    alert_eligible,
    to_wire,
)

__all__ = ["PerceptionLoop", "track_alert"]

log = logging.getLogger("edith.perception.wiring")
CLOSE_M = 150.0
ALERT_TTL_MS = 10 * 60_000
CLASS_W = {"person": 1.0, "vehicle": 0.8}


def track_alert(t: Track, op_lat: float, op_lon: float, now_ms: int, src: str) -> Alert:
    rng = range_m(op_lat, op_lon, t.geo.lat, t.geo.lon)
    close = rng < CLOSE_M and t.geo_quality == "metric"
    sig = AlertSignals(conf=t.conf, novelty=float(t.novelty), proximity=max(0.0, 1 - rng / 1000),
                       closing=0.0, recency=1.0, class_w=CLASS_W.get(t.cls, 0.0), aoi=0.0)
    return Alert(alert_id=f"al-{uuid.uuid4().hex[:10]}", tier="warning" if close else "caution",
                 score=score(sig), kind="contact_close" if close else "new_contact",
                 label=t.cls.upper(), ref=AlertRef(track_id=t.track_id),
                 bearing_deg=round(bearing_deg(op_lat, op_lon, t.geo.lat, t.geo.lon), 1) % 360,
                 range_m=round(rng, 1), ce_m=t.geo.ce_m,
                 row2=row2.contact(src, t.affiliation_src, t.affiliation,
                                   max(0.0, (now_ms - t.first_seen_ms) / 1000)),
                 actions=["watch", "mark", "dismiss"], gesture_dismiss=not close, signals=sig,
                 created_ms=now_ms, expires_ms=now_ms + ALERT_TTL_MS)


class PerceptionLoop:
    def __init__(self, comp, origin, fps: float = 10.0) -> None:
        self.c = comp
        self.p = Perception(origin, comp.cfg.companion_id)
        self.fs: dict[str, FrameSource] = {}
        self.od: dict[str, OffloadDetector] = {}
        self.pending: dict[str, list[tuple[int, list[dict]]]] = {}
        self.alerted: dict[str, str] = {}          # track_id -> alert_id
        # track_id -> (until_ms, range_m at match): a track that matched a live DISMISS disc
        # stays suppressed as that object for the disc's lifetime even if its (coasting)
        # estimate later drifts out of the 15 m disc; tier escalation and ≥30 % closure still
        # override, as in the engine (PLAN §3.5, C99).
        self.dismissed: dict[str, tuple[int, float]] = {}
        self.human: set[str] = set()               # tracks with watch/mark feedback
        self.stats = {"batches": 0, "processed": 0, "tracks": 0, "alerts": 0, "no_meta": 0}
        for a in comp.cfg.assets:
            self.p.add_feed(FeedConfig(a.asset_id, "metric", a.instance))
            self.fs[a.asset_id] = FrameSource(a.asset_id, a.instance, fps, bind=True)
            self.od[a.asset_id] = OffloadDetector(a.instance)
            self.pending[a.asset_id] = []
        bus = comp.bus
        bus.subscribe("glasses.input.event", self._on_input)
        bus.subscribe("feedback.*", self._on_feedback)
        bus.subscribe("tak.link", lambda _t, m: self.p.on_tak_status(m["state"], m["t_ms"]))
        bus.subscribe("tak.teammate", lambda _t, tp: self.p.on_teammate(tp.model_dump()))
        self._task: asyncio.Task | None = None

    def _on_feedback(self, _t: str, fb) -> None:
        tid = getattr(fb, "track_id", None)
        if tid is None:
            return
        if fb.verb in ("watch", "mark"):
            self.human.add(tid)
        elif fb.verb == "dismiss":
            t = self.c.world.tracks.get(tid)
            op = self.c.world.operator
            rng = range_m(op.lat, op.lon, t.geo.lat, t.geo.lon) if t is not None else 0.0
            self.dismissed[tid] = (self.c.clock.now_ms() + 600_000, rng)

    def _sticky_suppressed(self, t: Track, engine, now: int) -> bool:
        op = self.c.world.operator
        rng = range_m(op.lat, op.lon, t.geo.lat, t.geo.lon)
        hit = self.dismissed.get(t.track_id)
        if hit is None and engine.suppressed(t, now):
            self.dismissed[t.track_id] = hit = (now + 600_000, rng)
        if hit is None or now >= hit[0]:
            return False
        close = rng < CLOSE_M and t.geo_quality == "metric"   # CAUTION -> WARNING escalation
        closed = hit[1] > 0 and rng <= 0.7 * hit[1]
        return not (close or closed)

    def _on_input(self, _t: str, r: dict) -> None:
        k = r["body"].kind
        if k in ("ptt_down", "bt_ptt_down"):
            self.p.on_ptt(True)
        elif k in ("ptt_up", "bt_ptt_up"):
            self.p.on_ptt(False)

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._run(), name="perception")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        for f in self.fs.values():
            for s in (getattr(f, "meta_sock", None), getattr(f, "rtp_sock", None)):
                if s is not None:
                    s.close()
        for o in self.od.values():
            o.close()

    async def _run(self) -> None:
        last_self = 0
        while True:
            now = self.c.clock.now_ms()
            if now - last_self > 2000:  # self PLI for friendly association (C98)
                last_self = now
                op = self.c.world.operator
                self.p.on_teammate({"uid": "self", "pos": {"lat": op.lat, "lon": op.lon},
                                    "course_deg": 0.0, "speed_mps": 0.0, "ts_ms": now},
                                   is_self=True)
            for aid in self.fs:
                try:
                    self._poll(aid, now)
                except Exception:  # noqa: BLE001
                    log.exception("perception tick failed for %s", aid)
            await asyncio.sleep(0.05)

    def _poll(self, aid: str, now: int) -> None:
        fs = self.fs[aid]
        fs.poll()
        q = self.pending[aid]
        q += [(fid, dets) for fid, dets in self.od[aid].poll() if fid is not None]
        self.stats["batches"] += len(q)
        keep = []
        for fid, dets in q:
            meta = fs.sync.metas.get(fid)
            if meta is None:
                keep.append((fid, dets))
                continue
            if not self.p.scheduler.due(aid, now):
                continue
            self.stats["processed"] += 1
            for t in self.p.process(aid, meta, dets):
                self._on_track(t, now)
        self.stats["no_meta"] = len(keep)
        self.pending[aid] = keep[-20:]

    def _on_track(self, td: dict, now: int) -> None:
        c = self.c
        try:
            t = Track.model_validate(to_wire(td))
        except Exception:  # noqa: BLE001
            log.exception("invalid track from perception")
            return
        self.stats["tracks"] += 1
        c.world.tracks[t.track_id] = t
        c.bus.publish("track.update", {"track_id": t.track_id, "det_ids": list(t.det_ids),
                                       "status": t.status, "cls": t.cls,
                                       "assoc_friend_uid": t.assoc_friend_uid})
        bridge = c.gateway.projector
        engine = c.modules.get("alerts")
        suppressed = engine is not None and self._sticky_suppressed(t, engine, now)
        tak = c.modules.get("tak")
        if tak is not None and not suppressed:  # the DISMISS disc gates CoT too (C99)
            with contextlib.suppress(Exception):
                tak.publish_track(t)
        if t.status == "lost" and t.track_id in self.alerted and t.track_id not in self.human:
            from edith_common.models import AlertRef

            with contextlib.suppress(Exception):  # an alert never outlives its track
                bridge.apply(engine.clear(AlertRef(track_id=t.track_id), now))
            return
        if t.track_id in self.alerted or not alert_eligible(td) or suppressed:
            return
        if engine is None or not hasattr(bridge, "offer"):
            return
        a = c.world.assets.get(t.source_assets[0]) if t.source_assets else None
        op = c.world.operator
        al = track_alert(t, op.lat, op.lon, now, a.callsign if a else "DRONE")
        self.alerted[t.track_id] = al.alert_id
        self.stats["alerts"] += 1
        bridge.offer(al, now, t)
        if al.tier == "warning" and c.safety is not None:
            with contextlib.suppress(Exception):
                c.safety.core.on_warning(al.alert_id)
