"""World model: the companion's single picture (PLAN §1.1 "companion owns all state").

`World` keeps the latest `AssetState` per asset, tracks, the shown alert, the live proposal, the
operator pose, teammates and link status, bumps `version` on every change and publishes
`hud.dirty` on the bus. `snapshot()` is the god-view / test view.

`project(world, now_ms, seq)` is the projector seam (`HudProjectorPort`): until WS-H's
`edith_companion.hud` projector is wired in, `MinimalHudProjector` builds a schema-valid
`HudState` (assets, minimap, tape, voice, plus `hud_alert` / `hud_proposal` blocks that other
modules set as already-projected dicts).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Protocol

from edith_common.geo import SCENARIO_ORIGIN, Origin, bearing_deg, lla_to_enu, wrap360
from edith_common.models import AssetState, HudState

__all__ = ["World", "Operator", "HudProjectorPort", "MinimalHudProjector"]


@dataclass
class Operator:
    lat: float = SCENARIO_ORIGIN.lat
    lon: float = SCENARIO_ORIGIN.lon
    heading_deg: float = 0.0
    heading_unc_deg: float = 5.0


@dataclass
class World:
    origin: Origin = SCENARIO_ORIGIN
    bus: Any = None
    operator: Operator = field(default_factory=Operator)
    assets: dict[str, AssetState] = field(default_factory=dict)
    tracks: dict[str, dict] = field(default_factory=dict)
    teammates: dict[str, dict] = field(default_factory=dict)
    hud_alert: dict | None = None      # projected HudState.alert block (WS-H)
    hud_proposal: dict | None = None   # projected HudState.proposal block (WS-C/H)
    proposal: Any = None               # live CommandProposal (safety FSM, D3b) for HudBridge
    proposal_phase: str | None = None
    toast: dict | None = None
    toast_until_ms: int = 0
    voice: dict = field(default_factory=lambda: {"state": "idle"})
    tak: str = "off"
    mode: str = "day"
    declutter: str = "full"
    version: int = 0
    homes: dict[str, tuple[float, float]] = field(default_factory=dict)
    alerts: dict[str, Any] = field(default_factory=dict)  # alert_id -> Alert (offered)
    feeds: tuple = ()                  # hud.FeedView per drone with decoded video (perception)

    # ---- safety.ports.WorldView (D3b)
    def asset(self, asset_id: str) -> AssetState | None:
        return self.assets.get(asset_id)

    def asset_ids(self) -> list[str]:
        return list(self.assets)

    def home(self, asset_id: str) -> tuple[float, float] | None:
        return self.homes.get(asset_id)

    def track(self, track_id: str):
        t = self.tracks.get(track_id)
        return None if isinstance(t, dict) else t

    def teammate(self, uid: str):
        t = self.teammates.get(uid)
        return None if isinstance(t, dict) else t

    def alert(self, alert_id: str):
        return self.alerts.get(alert_id)

    def asset_for_ref(self, asset_ref: str) -> str | None:
        r = str(asset_ref).strip().lower().replace(" ", "")
        for aid, a in self.assets.items():
            n = a.chip.lower().lstrip("d")
            if r in (aid.lower(), a.chip.lower(), n, f"drone{n}", a.callsign.lower().replace(
                    " ", "")):
                return aid
        return None

    def changed(self) -> None:
        self.version += 1
        if self.bus is not None:
            self.bus.publish("hud.dirty", self.version)

    # ---- updates
    def set_asset(self, st: AssetState) -> None:
        old = self.assets.get(st.asset_id)
        self.assets[st.asset_id] = st
        if st.asset_id not in self.homes and st.link.state == "ok":
            self.homes[st.asset_id] = (st.pos.lat, st.pos.lon)
        if old is None or _hud_key(old) != _hud_key(st):
            self.changed()

    def set_operator_heading(self, heading_deg: float, unc: float | None = None) -> None:
        if abs(wrap360(heading_deg) - self.operator.heading_deg) < 0.5 and unc is None:
            return
        self.operator.heading_deg = wrap360(heading_deg)
        if unc is not None:
            self.operator.heading_unc_deg = unc
        self.changed()

    def set(self, **kw: Any) -> None:
        dirty = False
        for k, v in kw.items():
            if getattr(self, k) != v:
                setattr(self, k, v)
                dirty = True
        if dirty:
            self.changed()

    def snapshot(self) -> dict:
        return {
            "version": self.version,
            "operator": vars(self.operator).copy(),
            "assets": {k: v.model_dump(mode="json") for k, v in self.assets.items()},
            "tracks": dict(self.tracks),
            "teammates": dict(self.teammates),
            "alert": self.hud_alert, "proposal": self.hud_proposal, "toast": self.toast,
            "voice": dict(self.voice), "tak": self.tak,
        }


def _hud_key(a: AssetState) -> tuple:
    return (a.mode, a.armed, a.landed, a.link.state, round(a.battery_pct),
            a.failsafe.dll_countdown_s is not None and int(a.failsafe.dll_countdown_s),
            round(a.pos.lat, 5), round(a.pos.lon, 5), round(a.pos.alt_agl_m), a.task.status)


class HudProjectorPort(Protocol):
    def project(self, world: World, now_ms: int, seq: int) -> HudState: ...


class MinimalHudProjector:
    """Schema-valid HudState from the world; WS-H's projector replaces it (D3c)."""

    def __init__(self, minimap_range_m: float = 500.0) -> None:
        self.range_m = minimap_range_m

    def project(self, world: World, now_ms: int, seq: int) -> HudState:
        op = world.operator
        opo = Origin(op.lat, op.lon, world.origin.alt_msl_m, world.origin.geoid_n_m)
        entities: list[dict] = [{"ref": "self", "kind": "self", "marked": False, "rel_e_m": 0.0,
                                 "rel_n_m": 0.0, "heading_deg": op.heading_deg, "age_ms": 0,
                                 "stale": False}]
        carets: list[dict] = []
        assets: list[dict] = []
        for a in world.assets.values():
            e, n, _ = lla_to_enu(a.pos.lat, a.pos.lon, opo.alt_msl_m, opo)
            age = max(0, now_ms - a.link.last_heard_ms)
            entities.append({"ref": a.asset_id, "kind": "own_drone", "marked": False,
                             "rel_e_m": round(e, 1), "rel_n_m": round(n, 1),
                             "heading_deg": wrap360(a.att.yaw_deg), "label": a.chip,
                             "age_ms": age, "stale": a.link.state != "ok"})
            if math.hypot(e, n) > 1.0:
                carets.append({"ref": a.asset_id, "style": "own_drone",
                               "bearing_deg": round(bearing_deg(op.lat, op.lon, a.pos.lat,
                                                                a.pos.lon), 1)})
            ha: dict[str, Any] = {"asset_id": a.asset_id, "chip": a.chip,
                                  "mode_label": a.mode, "battery_pct": a.battery_pct,
                                  "link": a.link.state, "task_label": a.task.status or ""}
            if a.failsafe.dll_countdown_s is not None:
                ha["dll_countdown_s"] = a.failsafe.dll_countdown_s
            assets.append(ha)
        for uid, tm in world.teammates.items():
            if "lat" not in tm:
                continue
            e, n, _ = lla_to_enu(tm["lat"], tm["lon"], opo.alt_msl_m, opo)
            entities.append({"ref": uid, "kind": "friend", "marked": False,
                             "rel_e_m": round(e, 1), "rel_n_m": round(n, 1),
                             "label": tm.get("callsign"), "age_ms": 0, "stale": False})
        body: dict[str, Any] = {
            "seq": seq, "ts_ms": now_ms, "mode": world.mode, "declutter": world.declutter,
            "quiet": False,
            "operator": {"lat": op.lat, "lon": op.lon, "heading_deg": op.heading_deg,
                         "heading_unc_deg": op.heading_unc_deg},
            "status": {"tak": world.tak, "gps": "sim", "companion_battery_pct": None,
                       "data_age_ms": 0, "rec": True},
            "assets": assets,
            "minimap": {"range_m": self.range_m, "entities": entities, "clusters": []},
            "tape": {"carets": carets},
            "voice": dict(world.voice),
        }
        if world.hud_alert:
            body["alert"] = world.hud_alert
        if world.hud_proposal:
            body["proposal"] = world.hud_proposal
        if world.toast:
            body["toast"] = world.toast
        return HudState.model_validate(body)
