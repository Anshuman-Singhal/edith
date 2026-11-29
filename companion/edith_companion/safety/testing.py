"""Test doubles for the safety core: `FakeClock`, `SimpleWorld`, recording `FakeAdapter`, and
model factories. Used by `companion/tests/safety/` and reusable by other workstreams (D3a, D6,
D10a) until the real adapter/world exist. No D2 (MockVehicle) dependency."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from typing import Any

from edith_common.models import (
    Alert,
    AssetState,
    CommandIntent,
    Execution,
    Readback,
    ResolvedTarget,
    Step,
    TeammatePosition,
    Track,
)

from .ports import Draft

__all__ = ["FakeClock", "SimpleWorld", "FakeAdapter", "make_asset", "make_intent",
           "make_alert", "make_track", "make_teammate", "make_draft", "MOTION_OPS"]

T0 = 1_795_000_000_000
LAT0, LON0 = 40.0700, -88.6300
MOTION_OPS = frozenset({"arm", "takeoff", "goto", "orbit", "upload_mission", "start_mission",
                        "follow", "follow_reissue", "rtl", "land"})


class FakeClock:
    def __init__(self, t0_ms: int = T0):
        self.t = int(t0_ms)

    def now_ms(self) -> int:
        return self.t

    def advance(self, ms: int) -> int:
        self.t += int(ms)
        return self.t


# ---------------------------------------------------------------- factories
def make_asset(asset_id: str = "drone1", n: int = 1, *, landed: bool = False,
               link: str = "ok", battery: float = 80.0, alt_agl_m: float = 60.0,
               armed: bool | None = None) -> AssetState:
    return AssetState(
        asset_id=asset_id, callsign=f"DRONE {n}", chip=f"D{n}", kind="quad",
        link={"state": link, "last_heard_ms": T0},
        pos={"lat": LAT0, "lon": LON0, "alt_msl_m": 210.0 + (0 if landed else alt_agl_m),
             "alt_agl_m": 0.0 if landed else alt_agl_m},
        att={"roll_deg": 0, "pitch_deg": 0, "yaw_deg": 0},
        vel_ned={"n_mps": 0, "e_mps": 0, "d_mps": 0}, battery_pct=battery,
        mode="AUTO.LOITER" if not landed else "AUTO.LAND",
        armed=(not landed) if armed is None else armed, landed=landed,
        failsafe={"dll_action": "return"}, task={}, sensors=[])


def make_intent(text: str, *, session_id: str, kind: str = "response", verb: str | None = None,
                asset_ref: str | None = None, result: str = "ok", stop_via: str | None = None,
                intent_id: str | None = None, reject_reason: str | None = None,
                asr_conf: float | None = None) -> CommandIntent:
    return CommandIntent(
        intent_id=intent_id or f"in-{session_id}", session_id=session_id,
        utterance={"text": text, "asr_conf": asr_conf, "nbest": [text], "engine": "text",
                   "model_sha": "-", "norm_profile": "written"},
        heading_snapshot_deg=0.0, operator_pos={"lat": LAT0, "lon": LON0},
        parsed={"kind": kind, "verb": verb, "asset_ref": asset_ref, "stop_via": stop_via,
                "params": {}},
        slots=[], parser={"method": "grammar", "conf": 1.0}, result=result,
        reject_reason=reject_reason)


def make_alert(alert_id: str = "al-A", track_id: str = "trk-1", *, tier: str = "caution",
               t_ms: int = T0) -> Alert:
    return Alert(alert_id=alert_id, tier=tier, score=0.5, kind="new_contact", label="VEHICLE",
                 ref={"track_id": track_id}, bearing_deg=62.0, range_m=400.0, row2="DRONE 2",
                 actions=["watch", "mark", "dismiss"], gesture_dismiss=(tier != "warning"),
                 signals={"conf": .5, "novelty": .5, "proximity": .5, "closing": 0,
                          "recency": 1, "class_w": 1, "aoi": 0},
                 created_ms=t_ms, expires_ms=t_ms + 60_000)


def make_track(track_id: str = "trk-1", *, last_seen_ms: int = T0, lat: float = LAT0 + 0.003,
               lon: float = LON0 + 0.003, assoc: str | None = None) -> Track:
    return Track(track_id=track_id, alias="contact 1", cls="vehicle", conf=0.8, hits=4, window=5,
                 geo={"lat": lat, "lon": lon, "ce_m": 20.0}, vel={"e_mps": 0, "n_mps": 0},
                 geo_quality="metric", first_seen_ms=last_seen_ms, last_seen_ms=last_seen_ms,
                 source_assets=["drone2"], status="confirmed", novelty=1.0,
                 affiliation="unknown", affiliation_src="machine", assoc_friend_uid=assoc,
                 cot_uid=f"EDITH-c-trk-{track_id}", det_ids=[])


def make_teammate(uid: str = "tm-2", *, ts_ms: int = T0) -> TeammatePosition:
    return TeammatePosition(uid=uid, callsign="VIKING 1-2", team="cyan", role="tm",
                            pos={"lat": LAT0 + 0.001, "lon": LON0, "hae_m": 177.0},
                            course_deg=0.0, speed_mps=1.0, ts_ms=ts_ms, stale_ms=120_000,
                            source="sim")


def make_draft(asset_id: str, verb: str, *, landed: bool = False, alt: float = 60.0,
               radius: float = 100.0, track_id: str | None = None,
               follow_uid: str | None = None, lat: float = LAT0 + 0.002,
               lon: float = LON0 + 0.002) -> Draft:
    p: dict[str, Any] = {"alt_agl_m": alt}
    if verb in ("orbit", "observe"):
        p["radius_m"] = radius
    if verb == "follow":
        p["standoff_m"] = 30.0
    steps = []
    if landed and verb not in ("rtl", "land", "takeoff"):
        steps.append(Step(verb="takeoff", params={"alt_agl_m": alt}))
    if verb in ("rtl", "land"):
        p = {}
    steps.append(Step(verb=verb, params=p))
    area = None
    if verb == "search":
        area = [(lat, lon), (lat + 0.002, lon), (lat + 0.002, lon + 0.002), (lat, lon + 0.002)]
    rt = ResolvedTarget(lat=lat, lon=lon, alt_agl_m=alt, mgrs="16TCK6100236799",
                        label=verb.upper(), frozen_from_track=None)
    rb = Readback(rows=[f"{asset_id.upper()} → {verb.upper()}", f"ALT {alt:.0f} m"],
                  spoken=f"{asset_id} {verb}")
    return Draft(asset_id=asset_id, steps=steps, resolved_target=rt, readback=rb, area=area,
                 track_id=track_id, follow_uid=follow_uid)


# ---------------------------------------------------------------- world
class SimpleWorld:
    """Dict-backed `WorldView`."""

    def __init__(self, clock: FakeClock | None = None):
        self.clock = clock
        self.assets: dict[str, AssetState] = {}
        self.homes: dict[str, tuple[float, float]] = {}
        self.tracks: dict[str, Track] = {}
        self.teammates: dict[str, TeammatePosition] = {}
        self.alerts: dict[str, Alert] = {}

    def add_asset(self, a: AssetState, home: tuple[float, float] = (LAT0, LON0)) -> None:
        self.assets[a.asset_id] = a
        self.homes[a.asset_id] = home

    def update_asset(self, asset_id: str, **kw) -> None:
        a = self.assets[asset_id]
        upd: dict[str, Any] = {}
        if "link" in kw:
            upd["link"] = a.link.model_copy(update={"state": kw.pop("link")})
        if "alt_agl_m" in kw:
            alt = kw.pop("alt_agl_m")
            upd["pos"] = a.pos.model_copy(update={"alt_agl_m": alt, "alt_msl_m": 210.0 + alt})
        upd.update(kw)
        self.assets[asset_id] = a.model_copy(update=upd)

    def asset(self, asset_id: str) -> AssetState | None:
        return self.assets.get(asset_id)

    def asset_ids(self) -> list[str]:
        return list(self.assets)

    def home(self, asset_id: str) -> tuple[float, float] | None:
        return self.homes.get(asset_id)

    def track(self, track_id: str) -> Track | None:
        return self.tracks.get(track_id)

    def teammate(self, uid: str) -> TeammatePosition | None:
        return self.teammates.get(uid)

    def alert(self, alert_id: str) -> Alert | None:
        return self.alerts.get(alert_id)

    def asset_for_ref(self, asset_ref: str) -> str | None:
        r = asset_ref.lower().replace(" ", "")
        for aid, a in self.assets.items():
            n = a.chip[1:]
            if r in (aid.lower(), a.chip.lower(), n, f"drone{n}"):
                return aid
        return None


# ---------------------------------------------------------------- adapter
class FakeAdapter:
    """Recording `AssetPort`. Every call is appended to `calls` (dict with op, cls, asset_id,
    proposal_id, args, t) and, when `sink` is set, reported as an `outbound` event. A follow
    task is an adapter-side repeating task: `advance()` re-issues a reposition ≤1 Hz until
    `cancel_tasks`. With `authorize` set, a MOTION call the core has not authorized is recorded
    with `blocked=True` (it never reaches the asset). With `world` set and `instant=True`, arm/
    takeoff/hold/land update the world so composed tasks can progress."""

    def __init__(self, clock: FakeClock, *, world: SimpleWorld | None = None,
                 sink: Callable[[str, Any], None] | None = None,
                 authorize: Callable[[str, str | None], bool] | None = None,
                 instant: bool = False):
        self.clock = clock
        self.world = world
        self.sink = sink
        self.authorize = authorize
        self.instant = instant
        self.calls: list[dict] = []
        self.loops: dict[str, dict] = {}
        self._ids = itertools.count(1)

    # recording
    def _rec(self, op: str, asset_id: str, cls: str, proposal_id: str | None,
             step_idx: int, verb: str, **args) -> Execution:
        blocked = cls == "MOTION" and self.authorize is not None \
            and not self.authorize(asset_id, proposal_id)
        c = {"op": op, "cls": cls, "asset_id": asset_id, "proposal_id": proposal_id,
             "args": args, "t": self.clock.now_ms(), "blocked": blocked}
        self.calls.append(c)
        if self.sink is not None and not blocked:
            self.sink("outbound", {"asset_id": asset_id, "cls": cls, "msg": op,
                                   "proposal_id": proposal_id, "ts_ms": c["t"]})
        stop_id = args.get("stop_id")
        return Execution.model_construct(
            exec_id=f"ex-{next(self._ids)}", proposal_id=proposal_id, stop_id=stop_id,
            asset_id=asset_id, step_idx=step_idx, verb=verb,
            status="rejected" if blocked else "sent", mav_result=None, detail=op,
            ts_ms=c["t"])

    def motion(self) -> list[dict]:
        return [c for c in self.calls if c["cls"] == "MOTION"]

    def ops(self, asset_id: str | None = None) -> list[str]:
        return [c["op"] for c in self.calls if asset_id is None or c["asset_id"] == asset_id]

    def _w(self, asset_id: str, **kw) -> None:
        if self.instant and self.world is not None and asset_id in self.world.assets:
            self.world.update_asset(asset_id, **kw)

    # AssetPort
    def cancel_tasks(self, asset_id: str) -> list[str]:
        self.calls.append({"op": "cancel_tasks", "cls": "INTERNAL", "asset_id": asset_id,
                           "proposal_id": None, "args": {}, "t": self.clock.now_ms(),
                           "blocked": False})
        lp = self.loops.pop(asset_id, None)
        return [f"follow:{lp['proposal_id']}"] if lp else []

    def hold(self, asset_id, *, stop_id):
        self._w(asset_id, mode="AUTO.LOITER")
        return self._rec("hold", asset_id, "SAFE", None, 0, "hold", stop_id=stop_id)

    def arm(self, asset_id, *, proposal_id, step_idx):
        e = self._rec("arm", asset_id, "MOTION", proposal_id, step_idx, "arm")
        if e.status == "sent":
            self._w(asset_id, armed=True)
        return e

    def takeoff(self, asset_id, alt_agl_m, *, proposal_id, step_idx):
        e = self._rec("takeoff", asset_id, "MOTION", proposal_id, step_idx, "takeoff",
                      alt=alt_agl_m)
        if e.status == "sent":
            self._w(asset_id, landed=False, alt_agl_m=alt_agl_m)
        return e

    def goto(self, asset_id, lat, lon, alt_agl_m, *, proposal_id, step_idx):
        return self._rec("goto", asset_id, "MOTION", proposal_id, step_idx, "goto",
                         lat=lat, lon=lon, alt=alt_agl_m)

    def orbit(self, asset_id, lat, lon, radius_m, alt_agl_m, *, proposal_id, step_idx,
              verb="orbit"):
        return self._rec("orbit", asset_id, "MOTION", proposal_id, step_idx, verb,
                         lat=lat, lon=lon, radius=radius_m, alt=alt_agl_m)

    def upload_mission(self, asset_id, area, alt_agl_m, *, takeoff, proposal_id, step_idx):
        return self._rec("upload_mission", asset_id, "MOTION", proposal_id, step_idx, "search",
                         area=list(area), alt=alt_agl_m, takeoff=takeoff)

    def start_mission(self, asset_id, *, proposal_id, step_idx):
        e = self._rec("start_mission", asset_id, "MOTION", proposal_id, step_idx, "search")
        if e.status == "sent":
            self._w(asset_id, landed=False, alt_agl_m=60.0)
        return e

    def follow(self, asset_id, uid, standoff_m, *, proposal_id, step_idx):
        e = self._rec("follow", asset_id, "MOTION", proposal_id, step_idx, "follow",
                      uid=uid, standoff=standoff_m)
        if e.status == "sent":
            self.loops[asset_id] = {"proposal_id": proposal_id, "uid": uid, "step_idx": step_idx,
                                    "next": self.clock.now_ms() + 1000}
        return e

    def rtl(self, asset_id, *, proposal_id, step_idx):
        return self._rec("rtl", asset_id, "MOTION", proposal_id, step_idx, "rtl")

    def land(self, asset_id, *, proposal_id, step_idx):
        return self._rec("land", asset_id, "MOTION", proposal_id, step_idx, "land")

    # repeating tasks
    def advance(self) -> None:
        now = self.clock.now_ms()
        for aid, lp in list(self.loops.items()):
            while lp["next"] <= now and aid in self.loops:
                self._rec("follow_reissue", aid, "MOTION", lp["proposal_id"], lp["step_idx"],
                          "follow")
                lp["next"] += 1000
