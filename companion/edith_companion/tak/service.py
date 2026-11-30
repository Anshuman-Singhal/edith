"""`TakService`: the companion's only CoT egress and its TAK inbound (interfaces §7).

WS-B wiring (all calls are sync and must run on the service's asyncio loop):

    tak = TakService(TakConfig(companion_id="companion-01", transport="mesh-emu"), clock)
    tak.on_teammate(lambda tp: perception.on_teammate(tp.model_dump()))   # TeammatePosition
    tak.on_link_state(lambda state, t_ms: ...)   # "ok" | "lost"; feed HudState.status.tak,
                                                 # perception.on_tak_status, the tak_link alert
    await tak.start()
    tak.publish_track(track)        # every Track update (status new is ignored; lost/dismissed
                                    # retract; friend-associated tracks are never published)
    tak.on_feedback(feedback)       # dismiss → t-x-d-d ≤1 s; mark → h-e now; undo_dismiss;
                                    # reclassify (human affiliation)
    tak.track_lost(track_id)        # same as publish_track(status=lost)
    tak.update_self(lat, lon, alt_msl_m, course_deg, speed_mps)   # PLI every 10 s
    tak.publish_asset(asset_state)  # own quad PLI 1 Hz (stops while the asset link is lost)
    tak.publish_spi(chip, lat, lon, alt_msl_m) / tak.clear_spi(chip)  # camera SPI 1 Hz
    tak.publish_point(name, lat, lon, alt_msl_m)                     # NAI / checkpoint
    tak.link_state, tak.teammates, tak.stats, tak.guard.refusals
    await tak.stop()

Rates: tracks ≤1 Hz per uid (a how/type change goes out at once) and re-sent at least every
30 s while live. While the link is `lost` every outbound event goes to the SQLite outbox
(except the `mesh` self PLI, which is the beacon peers need to hear us at all); recovery sends
lookback → queue → latest live-track states (incl. LKPs), dropping expired. Every flushed event
is re-checked against the current track state and the scope guard first: nothing describing a
track that has since become friend-associated, dismissed or retracted is re-sent (C52, C99).
Rows a previous process left in the same file carry their stored provenance; of those only
deletes and human rows (MARK, reclassify, NAI) are sent (R2-1). The flush is a task that
yields to the loop every `FLUSH_BATCH` rows (events built meanwhile queue behind it); a row
leaves the outbox only once sent.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from edith_common.clock import ScaledClock
from edith_common.geo import SCENARIO_ORIGIN, Origin, hae_m, range_m, wrap360
from edith_common.models import AssetState, Feedback, TeammatePosition, Track

from . import events as E
from .cot import CotEvent, parse, to_xml
from .guard import Provenance, ScopeGuard
from .link import LinkMonitor, Outbox, Queued
from .transports import Transport, make_transport

__all__ = ["TakConfig", "TakService", "to_teammate"]

log = logging.getLogger("edith.tak")


@dataclass
class TakConfig:
    companion_id: str = "companion-01"
    transport: str = "mesh-emu"           # mesh | mesh-emu | tcp | memory
    host: str = "127.0.0.1"
    mcast_iface: str = "0.0.0.0"
    port_base: int | None = None          # None → EDITH_PORT_BASE
    exercise: bool = True                 # sim: EXERCISE remarks, self how=m-s (C55)
    callsign: str = "VIKING 1-1"
    team: str = "Cyan"
    role: str = "Team Lead"
    origin: Origin = SCENARIO_ORIGIN      # geoid N for hae; ground hae for tracks
    outbox_path: str | None = None        # the companion passes <run_dir>/tak_outbox.sqlite;
                                          # None → $EDITH_RUN_DIR/…, else in memory
    mesh_lost_after_s: float = 12.0
    track_min_interval_s: float = 1.0
    track_heartbeat_s: float = 30.0
    self_interval_s: float = 10.0
    asset_interval_s: float = 1.0
    spi_interval_s: float = 1.0
    disc_radius_m: float = 15.0
    disc_ttl_s: float = 600.0
    delete_fallback_stale_now: bool = False   # ATAK-CIV t-x-d-d fallback (UNVERIFIED)


@dataclass
class _TrackState:
    track_id: str
    uid: str
    cls: str
    track: Track
    marked: bool = False
    affiliation: str = "unknown"
    affiliation_src: str = "machine"
    live: bool = False
    lost: bool = False
    lkp_sent: bool = False
    dismissed: bool = False
    assoc: str | None = None
    pending: bool = False
    last_sent_ms: int = -(10**15)
    last_ev: CotEvent | None = None


@dataclass
class _Periodic:
    make: Callable[[int], CotEvent]
    kind: str
    interval_ms: int
    last_ms: int = -(10**15)


@dataclass
class _Disc:
    cls: str
    lat: float
    lon: float
    until_ms: int
    track_id: str


def _outbox_path(cfg: TakConfig) -> str:
    if cfg.outbox_path is not None:
        return cfg.outbox_path
    run_dir = os.environ.get("EDITH_RUN_DIR")
    if not run_dir:
        return ":memory:"
    os.makedirs(run_dir, exist_ok=True)
    return os.path.join(run_dir, "tak_outbox.sqlite")


def to_teammate(ev: CotEvent, transport: str) -> TeammatePosition | None:
    """Inbound friendly ground PLI → `TeammatePosition` (None for anything else; raises
    `ValidationError` for a malformed one)."""
    if not ev.type.startswith("a-f-G") or not (-90 <= ev.lat <= 90):
        return None
    sim = ev.how == "m-s" or (ev.remarks or "").startswith("EXERCISE")
    return TeammatePosition(
        uid=ev.uid, callsign=ev.callsign or ev.uid, team=ev.group_name or "",
        role=ev.group_role or "", pos={"lat": ev.lat, "lon": ev.lon, "hae_m": ev.hae},
        course_deg=wrap360(ev.course or 0.0), speed_mps=max(0.0, ev.speed or 0.0),
        ts_ms=ev.time_ms, stale_ms=ev.stale_ms,
        source="sim" if sim else ("server" if transport == "tcp" else "mesh"))


class TakService:
    def __init__(self, config: TakConfig | None = None, clock: ScaledClock | None = None, *,
                 transport: Transport | None = None):
        self.cfg = cfg = config or TakConfig()
        self.clock = clock or ScaledClock.from_env()
        self.transport = transport or make_transport(cfg.transport, cfg.host, cfg.port_base,
                                                     cfg.mcast_iface)
        self.transport.on_packet, self.transport.on_down = self._on_packet, self._on_transport_down
        self.guard = ScopeGuard()
        self.outbox = Outbox(_outbox_path(cfg), now_ms=self.clock.now_ms())
        self.monitor = LinkMonitor(self.transport.name, self.clock.now_ms(),
                                   mesh_lost_after_s=cfg.mesh_lost_after_s,
                                   on_change=self._on_link_change)
        self.teammates: dict[str, TeammatePosition] = {}
        self.stats = {"sent": 0, "queued": 0, "refused": 0, "inbound": 0, "inbound_errors": 0,
                      "pings": 0, "flushes": 0, "flush_dropped": 0}
        self._own_prefix = f"EDITH-{cfg.companion_id}-"
        self._tracks: dict[str, _TrackState] = {}
        self._live: dict[str, CotEvent] = {}          # uid → latest live track event
        self._periodic: dict[str, _Periodic] = {}
        self._discs: list[_Disc] = []
        self._lookback: deque[tuple[int, str, str, int, int, bytes, Provenance]] = deque()
        self._last_ping_ms = -(10**15)
        self._tm_cbs: list[Callable[[TeammatePosition], None]] = []
        self._link_cbs: list[Callable[[str, int], None]] = []
        self._cot_cbs: list[Callable[[CotEvent], None]] = []
        self._task: asyncio.Task | None = None
        self._flushing: asyncio.Task | None = None    # a recovery flush yielding to the loop

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        await self.transport.start(self._on_packet, self._on_transport_down)
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        for t in (self._task, self._flushing):
            if t:
                t.cancel()
                await asyncio.gather(t, return_exceptions=True)
        await self.transport.stop()

    async def _run(self) -> None:
        while True:
            now = self.clock.now_ms()
            try:
                self.tick(now)
            except Exception:  # a bug in one tick path must not stop pings and PLIs
                log.exception("TAK tick failed")
            wait_ms = 100
            dl = self.monitor.deadline_ms()
            if dl is not None:
                wait_ms = max(1, min(wait_ms, dl - now))
            await self.clock.asleep(wait_ms / 1000)

    # ------------------------------------------------------------ callbacks / state
    def on_teammate(self, cb: Callable[[TeammatePosition], None]) -> None:
        self._tm_cbs.append(cb)

    def on_link_state(self, cb: Callable[[str, int], None]) -> None:
        self._link_cbs.append(cb)

    def on_cot(self, cb: Callable[[CotEvent], None]) -> None:
        """Every parsed inbound peer event (own echoes excluded)."""
        self._cot_cbs.append(cb)

    @property
    def link_state(self) -> str:
        return self.monitor.state

    # ------------------------------------------------------------ egress (the only one)
    def _emit(self, ev: CotEvent, prov: Provenance, now: int, keep_until_ms: int | None = None
              ) -> bool:
        """Guard, then send (link ok) or queue (lost). `keep_until_ms`: how long a queued copy
        stays worth replaying, when that differs from the event's own stale."""
        if self.guard.check(ev, prov) is not None:
            self.stats["refused"] += 1
            return False
        data = to_xml(ev).encode()
        if prov.kind == "track":
            self._live[ev.uid] = ev
        elif prov.kind in ("delete", "retract"):
            self._live.pop(ev.uid, None)
        keep = ev.stale_ms if keep_until_ms is None else keep_until_ms
        if self.monitor.state == "ok" and self._flushing is None:  # mid-flush: queue behind it
            self.transport.send(data)
            self.stats["sent"] += 1
            self._lookback.append((now, ev.uid, prov.kind, ev.time_ms, keep, data, prov))
            horizon = now - int((self.monitor.lost_after_s + 2.0) * 1000)
            while self._lookback and self._lookback[0][0] < horizon:
                self._lookback.popleft()
        elif prov.kind == "self" and self.monitor.mode == "mesh":
            self.transport.send(data)  # the mesh beacon: peers can't answer what they never hear
            self.stats["sent"] += 1
        else:
            self.outbox.enqueue(ev.uid, prov.kind, ev.time_ms, keep, data,
                                droppable=prov.kind == "track" and ev.how == "m-f", prov=prov)
            self.stats["queued"] += 1
        return True

    def _send_ping(self, now: int) -> None:
        ev = E.build_ping(self.cfg.companion_id, now, self.cfg.exercise)
        if self.guard.check(ev, Provenance("ping")) is None:
            self.monitor.on_ping_sent(now)
            self.transport.send(to_xml(ev).encode())
            self.stats["pings"] += 1
        self._last_ping_ms = now

    def _on_link_change(self, state: str, now: int) -> None:
        if state == "lost":
            horizon = now - int((self.monitor.lost_after_s + 2.0) * 1000)
            rows = [r[1:] for r in self._lookback if r[0] >= horizon]
            self._lookback.clear()
            self.outbox.add_lookback(rows)
        elif state == "ok":
            self._start_flush()
        for cb in self._link_cbs:
            cb(state, now)

    FLUSH_BATCH = 500

    def _start_flush(self) -> None:
        """On the loop the flush is a task that yields after every `FLUSH_BATCH` rows (and new
        events queue behind it); without a running loop (sync callers) it runs to the end."""
        if self._flushing is not None:
            return                          # the running flush re-reads the link per batch
        steps = self._flush()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            for _ in steps:
                pass
            return

        async def run() -> None:
            try:
                for _ in steps:
                    await asyncio.sleep(0)
            except Exception:  # noqa: BLE001 - the rows stay queued for the next recovery
                log.exception("TAK flush failed")
            finally:
                self._flushing = None
        self._flushing = loop.create_task(run())

    def _flush(self):
        """Recovery order (C54, C99): lookback → queue → latest live-track states, each event
        re-checked against what we know *now*. A track update followed by a delete of its uid
        is dropped (the delete keeps its place; an undo after it is sent after it). Rows a
        previous process queued (`restored`, R2-1) have no live state: only retractions and
        human rows (MARK, reclassify, NAI) go, re-checked against their stored provenance and
        the last stored association/dismissal of their uid. A generator: it yields after each
        batch; a row leaves the outbox only once it was sent (or dropped by the re-check), and
        a link lost mid-flush leaves the rest queued."""
        handled: list[int] = []
        try:
            while True:
                if self.monitor.state != "ok":
                    return
                batch = self.outbox.take(self.clock.now_ms(), self.FLUSH_BATCH)
                if not batch:
                    break
                by_uid = {st.uid: st for st in self._tracks.values()}
                for q in batch:
                    self._flush_one(q, by_uid)
                    handled.append(q.seq)
                self.outbox.done(handled)
                handled.clear()
                yield
            now = self.clock.now_ms()
            by_uid = {st.uid: st for st in self._tracks.values()}
            for uid, ev in list(self._live.items()):
                if ev.stale_ms > now:
                    self._flush_one(Queued(uid, "track", to_xml(ev).encode(),
                                           Provenance("track")), by_uid)
            self.stats["flushes"] += 1
        finally:
            self.outbox.done(handled)
            self.outbox.release()

    def _flush_one(self, q: Queued, by_uid: dict[str, _TrackState]) -> None:
        if not (q.kind == "track" and q.retracted) and self._still_sendable(q, by_uid.get(q.uid)):
            self.transport.send(q.data)
            self.stats["sent"] += 1
        else:
            self.stats["flush_dropped"] += 1

    def _still_sendable(self, q: Queued, st: _TrackState | None) -> bool:
        ev = parse(q.data)
        gone = st is not None and (st.assoc or st.dismissed or not st.live)
        if q.restored:
            if q.kind not in ("delete", "retract") and not (
                    q.prov.affiliation_src == "human" or ev.how == "h-e"):
                return False  # a machine row nobody can re-check (R2-1)
            if q.kind == "track" and (gone or q.last_gone):
                return False
            return self.guard.check(ev, q.prov) is None
        if q.kind == "track" and gone:
            return False  # friend-associated, dismissed or retracted since it was queued
        prov = self._prov(st, q.kind) if st is not None else q.prov
        return self.guard.check(ev, prov) is None

    def _on_transport_down(self) -> None:
        self.monitor.force_lost(self.clock.now_ms())

    # ------------------------------------------------------------ inbound
    def _on_packet(self, data: bytes) -> None:
        try:
            self._handle_packet(data)
        except Exception as e:  # malformed peer traffic (or a callback bug) is never fatal
            self.stats["inbound_errors"] += 1
            log.warning("bad inbound CoT: %s", e)

    def _handle_packet(self, data: bytes) -> None:
        now = self.clock.now_ms()
        ev = parse(data)
        self.stats["inbound"] += 1
        if ev.type == "t-x-c-t-r":
            if ev.uid.startswith(self._own_prefix):
                self.monitor.on_inbound("pong", now)
            return
        if ev.uid.startswith(self._own_prefix):
            return  # our own multicast/fan-out echo
        if self.monitor.mode != "tcp":
            self.monitor.on_inbound("cot", now)
        for cb in self._cot_cbs:
            cb(ev)
        tp = to_teammate(ev, self.transport.name)
        if tp is not None:
            self.teammates[tp.uid] = tp
            for cb in self._tm_cbs:
                cb(tp)

    # ------------------------------------------------------------ periodic tick
    def tick(self, now: int | None = None) -> None:
        now = self.clock.now_ms() if now is None else now
        piv = self.monitor.ping_interval_s
        if piv and now - self._last_ping_ms >= piv * 1000:
            self._send_ping(now)
        self.monitor.check(now)
        for p in list(self._periodic.values()):
            if now - p.last_ms >= p.interval_ms:
                self._emit_periodic(p, now)
        min_iv = int(self.cfg.track_min_interval_s * 1000)
        hb = int(self.cfg.track_heartbeat_s * 1000)
        for st in self._tracks.values():
            if not st.live or st.lost:
                continue
            since = now - st.last_sent_ms
            if (st.pending and since >= min_iv) or since >= hb:
                self._send_track(st, now)
        self._discs = [d for d in self._discs if d.until_ms > now]

    def _emit_periodic(self, p: _Periodic, now: int) -> None:
        ev = p.make(now)
        self._emit(ev, Provenance(p.kind), now)
        p.last_ms = now

    def _set_periodic(self, uid: str, make, kind: str, interval_s: float) -> None:
        now = self.clock.now_ms()
        p = self._periodic.get(uid)
        if p is None:
            p = self._periodic[uid] = _Periodic(make, kind, int(interval_s * 1000))
            self._emit_periodic(p, now)
        else:
            p.make = make

    # ------------------------------------------------------------ PLI / points
    def _hae(self, alt_msl_m: float) -> float:
        return hae_m(alt_msl_m, self.cfg.origin)

    def update_self(self, lat: float, lon: float, alt_msl_m: float | None = None,
                    course_deg: float = 0.0, speed_mps: float = 0.0, ce_m: float = 10.0) -> None:
        c = self.cfg
        hae = self._hae(c.origin.alt_msl_m if alt_msl_m is None else alt_msl_m)
        self._set_periodic(
            "self", lambda now: E.build_self(c.companion_id, now, lat, lon, hae, callsign=c.callsign,
                                               team=c.team, role=c.role, course=course_deg,
                                               speed=speed_mps, ce=ce_m, exercise=c.exercise),
            "self", c.self_interval_s)

    def publish_asset(self, asset: AssetState) -> None:
        c = self.cfg
        key = f"asset:{asset.chip}"
        if asset.link.state == "lost":
            self._periodic.pop(key, None)  # don't assert a position we no longer hear
            return
        pos, v = asset.pos, asset.vel_ned
        hae = self._hae(pos.alt_msl_m)
        self._set_periodic(
            key, lambda now: E.build_asset(c.companion_id, now, chip=asset.chip,
                                           callsign=asset.callsign, lat=pos.lat, lon=pos.lon,
                                           hae=hae, vel_n=v.n_mps, vel_e=v.e_mps,
                                           exercise=c.exercise),
            "asset", c.asset_interval_s)

    def publish_spi(self, chip: str, lat: float, lon: float, alt_msl_m: float | None = None) -> None:
        c = self.cfg
        hae = self._hae(c.origin.alt_msl_m if alt_msl_m is None else alt_msl_m)
        self._set_periodic(
            f"spi:{chip}", lambda now: E.build_spi(c.companion_id, now, chip=chip, lat=lat,
                                                   lon=lon, hae=hae, exercise=c.exercise),
            "spi", c.spi_interval_s)

    def clear_spi(self, chip: str) -> None:
        self._periodic.pop(f"spi:{chip}", None)

    def publish_point(self, name: str, lat: float, lon: float, alt_msl_m: float | None = None,
                      text: str | None = None) -> bool:
        c = self.cfg
        hae = self._hae(c.origin.alt_msl_m if alt_msl_m is None else alt_msl_m)
        now = self.clock.now_ms()
        return self._emit(E.build_point(name, now, lat=lat, lon=lon, hae=hae, text=text,
                                        exercise=c.exercise), Provenance("point"), now)

    # ------------------------------------------------------------ tracks
    def _track_event(self, st: _TrackState, now: int) -> CotEvent:
        t = st.track
        return E.build_track(self.cfg.companion_id, now, track_id=st.track_id, cls=st.cls,
                             lat=t.geo.lat, lon=t.geo.lon, hae=self._hae(self.cfg.origin.alt_msl_m),
                             ce=t.geo.ce_m, alias=t.alias, conf=t.conf, vel_e=t.vel.e_mps,
                             vel_n=t.vel.n_mps, marked=st.marked, affiliation=st.affiliation,
                             affiliation_src=st.affiliation_src, uid=st.uid,
                             exercise=self.cfg.exercise)

    def _prov(self, st: _TrackState, kind: str = "track") -> Provenance:
        return Provenance(kind, st.affiliation_src, st.assoc, st.track_id, st.dismissed)

    def _refuse_cls(self, st: _TrackState, now: int) -> bool:
        if st.cls in ("person", "vehicle"):
            return False
        self.guard.refuse(CotEvent(st.uid, f"a-u-?{st.cls}", "m-f", now, now),
                           self._prov(st), f"no §7 type for class {st.cls!r}")
        self.stats["refused"] += 1
        return True

    def _send_track(self, st: _TrackState, now: int) -> bool:
        if self._refuse_cls(st, now):
            return False
        ev = self._track_event(st, now)
        st.pending = False
        if not self._emit(ev, self._prov(st), now):
            return False
        st.live, st.last_sent_ms, st.last_ev = True, now, ev
        return True

    def _retract(self, st: _TrackState, now: int) -> None:
        if st.live and st.last_ev is not None:
            self._emit(E.build_delete(st.last_ev, now, self.cfg.exercise),
                       self._prov(st, "delete"), now)
            if self.cfg.delete_fallback_stale_now:  # same event, already stale (ATAK-CIV)
                self._emit(st.last_ev.with_(time_ms=now, start_ms=None, stale_ms=now),
                           self._prov(st, "retract"), now, keep_until_ms=st.last_ev.stale_ms)
        st.live = False

    def _in_disc(self, st: _TrackState) -> bool:
        g = st.track.geo
        return any(d.cls == st.cls and d.track_id != st.track_id
                   and range_m(d.lat, d.lon, g.lat, g.lon) <= self.cfg.disc_radius_m
                   for d in self._discs)

    def publish_track(self, track: Track) -> str:
        """Feed every track update. Returns what happened: sent|pending|unconfirmed|friend|
        disc|dismissed|retracted|lkp|lost|refused."""
        now = self.clock.now_ms()
        st = self._tracks.get(track.track_id)
        if st is None:
            if track.status == "new":
                return "unconfirmed"
            st = self._tracks[track.track_id] = _TrackState(
                track.track_id, track.cot_uid or f"{self._own_prefix}trk-{track.track_id}",
                track.cls, track)
        st.track, st.cls = track, track.cls
        if track.assoc_friend_uid:
            st.assoc = track.assoc_friend_uid
            self._retract(st, now)  # published before association → delete; else nothing
            return "friend"
        st.assoc = None
        if track.status == "dismissed":
            self._dismiss(st, now)
            return "dismissed"
        if track.status == "lost":
            return self._lose(st, now)
        if track.status == "marked":
            st.marked = True
        if track.affiliation_src == "human":
            st.affiliation, st.affiliation_src = track.affiliation, "human"
        elif st.affiliation_src != "human":
            st.affiliation, st.affiliation_src = track.affiliation, track.affiliation_src
        if st.dismissed:
            return "dismissed"
        st.lost = st.lkp_sent = False
        if self._refuse_cls(st, now):
            return "refused"
        human = st.marked or st.affiliation_src == "human"
        if not st.live and not human and self._in_disc(st):
            self.guard.refuse(self._track_event(st, now), self._prov(st),
                               "inside a DISMISS disc (C99)")
            self.stats["refused"] += 1
            return "disc"
        if st.live and st.last_ev is not None:
            nxt = self._track_event(st, now)
            same = (nxt.type, nxt.how) == (st.last_ev.type, st.last_ev.how)
            if same and now - st.last_sent_ms < self.cfg.track_min_interval_s * 1000:
                st.pending = True
                return "pending"
        return "sent" if self._send_track(st, now) else "refused"

    def _dismiss(self, st: _TrackState, now: int) -> None:
        if not st.dismissed:
            g = st.track.geo
            self._discs.append(_Disc(st.cls, g.lat, g.lon, now + int(self.cfg.disc_ttl_s * 1000),
                                     st.track_id))
        st.dismissed = True
        self._retract(st, now)

    def _lose(self, st: _TrackState, now: int) -> str:
        if not st.live or st.last_ev is None:
            return "lost"
        if st.last_ev.how == "h-e":  # MARKed: never auto-deleted; one LKP re-send (C99)
            if not st.lkp_sent:
                ev = E.build_lkp(st.last_ev, now, st.track.last_seen_ms, self.cfg.exercise)
                if self._emit(ev, self._prov(st), now):
                    st.last_ev, st.last_sent_ms = ev, now
                st.lkp_sent = True
            st.lost = True
            return "lkp"
        st.lost = True
        self._retract(st, now)
        return "retracted"

    def track_lost(self, track_id: str) -> str:
        st = self._tracks.get(track_id)
        return self._lose(st, self.clock.now_ms()) if st else "lost"

    def on_feedback(self, fb: Feedback) -> None:
        now = self.clock.now_ms()
        st = self._tracks.get(fb.track_id)
        if st is None:
            return
        if fb.verb == "dismiss":
            self._dismiss(st, now)
        elif fb.verb == "undo_dismiss":
            self._discs = [d for d in self._discs if d.track_id != st.track_id]
            st.dismissed = False
            if not st.lost and st.assoc is None:
                self._send_track(st, now)
        elif fb.verb in ("mark", "reclassify"):
            if fb.verb == "mark":
                st.marked = True
            elif fb.affiliation:
                st.affiliation, st.affiliation_src = fb.affiliation, "human"
            if not st.dismissed and not st.lost and st.assoc is None:
                self._send_track(st, now)
