"""Resolver: parsed CommandIntent -> asset, steps, resolved target and read-back rows (voice §4).

Clock + range are taken relative to `heading_snapshot_deg` (heading at PTT release) from the
operator position; grids use the preloaded GZD; named points come from the scenario gazetteer;
contacts resolve to the fused track position, frozen when the proposal is confirmed (C51).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from edith_common.geo import (
    Origin,
    bearing_from_clock,
    enu_to_lla,
    from_mgrs,
    lla_to_enu,
    to_mgrs,
    wrap360,
)
from edith_common.models import CommandIntent

from .lexicon import CARDINAL_DEG, FOLLOW_FRIENDLY_ONLY
from .normalize import Gazetteer

DEFAULT_ALT_M = 60
DEFAULT_ORBIT_R_M = 100
DEFAULT_SEARCH_M = 300
DEFAULT_STANDOFF_M = 30
TEAMMATE_PLI_MAX_S = 30.0
COMPOSE_TAKEOFF = {"goto", "orbit", "observe", "search", "follow"}  # C09

VERB_LABEL = {
    "takeoff": "LAUNCH", "goto": "GO TO", "orbit": "ORBIT", "observe": "OBSERVE",
    "search": "SEARCH", "follow": "FOLLOW", "rtl": "RETURN HOME", "land": "LAND",
}


@dataclass
class ResolveContext:
    origin: Origin
    operator_pos: tuple[float, float]  # lat, lon (at PTT release)
    heading_snapshot_deg: float = 0.0
    gazetteer: Gazetteer = field(default_factory=Gazetteer)
    teammates: dict[str, dict] = field(default_factory=dict)  # "VIKING 1-2" -> {lat, lon, age_s, uid}
    tracks: dict[str, dict] = field(default_factory=dict)  # "contact 3" -> {track_id, cls, lat, lon}
    assets: dict[str, dict] = field(default_factory=dict)  # "drone1" -> {landed: bool}

    def point_lla(self, name: str) -> tuple[float, float]:
        from .normalize import slugify

        p = self.gazetteer.by_slug[slugify(name)]
        lat, lon, _ = enu_to_lla(float(p["e"]), float(p["n"]), 0.0, self.origin)
        return float(lat), float(lon)


@dataclass
class Resolution:
    result: str  # ok | say_again | rejected
    reason: str | None = None
    asset_id: str | None = None
    steps: list[dict] = field(default_factory=list)
    resolved_target: dict | None = None
    rows: list[str] = field(default_factory=list)
    spoken: str = ""


def mgrs8(mgrs: str) -> str:
    """`16TCK6100236799` (any precision) -> `16T CK 6100 3679` (8-digit, truncated)."""
    s = mgrs.replace(" ", "").upper()
    i = 0
    while not s[i:].isdigit():
        i += 1
    head, digits = s[:i], s[i:]
    half = len(digits) // 2
    e, n = digits[:half], digits[half:]
    e, n = (e + "0000")[:4], (n + "0000")[:4]
    return f"{head[:-2]} {head[-2:]} {e} {n}"


def fmt_range(m: float) -> str:
    if m >= 1000:
        km = m / 1000
        return f"{km:.1f} km" if km != int(km) else f"{int(km)} km"
    return f"{int(round(m))} m"


def _offset(lat: float, lon: float, brg_deg: float, dist_m: float, origin: Origin) -> tuple[float, float]:
    e0, n0, _ = lla_to_enu(lat, lon, 0.0, origin)
    e = e0 + dist_m * math.sin(math.radians(brg_deg))
    n = n0 + dist_m * math.cos(math.radians(brg_deg))
    la, lo, _ = enu_to_lla(e, n, 0.0, origin)
    return float(la), float(lo)


def _say_again(slot: str) -> Resolution:
    return Resolution(result="say_again", reason=f"say_again:{slot}")


def resolve(intent: CommandIntent, ctx: ResolveContext) -> Resolution:
    if intent.result != "ok":
        return Resolution(result=intent.result, reason=intent.reject_reason)
    p = intent.parsed
    if p.kind != "command":
        return Resolution(result="ok", asset_id=p.asset_ref)
    asset = p.asset_ref
    verb = p.verb
    params = p.params.model_dump(exclude_none=True) if p.params is not None else {}
    alt = float(params.get("alt_agl_m", DEFAULT_ALT_M))
    landed = bool(ctx.assets.get(asset, {}).get("landed", False))
    t = p.target.model_dump(exclude_none=True) if p.target is not None else None
    heading = intent.heading_snapshot_deg
    if heading is None:
        heading = ctx.heading_snapshot_deg
    op_lat, op_lon = ctx.operator_pos

    lat = lon = None
    tgt_label = ""  # row A target text
    mgrs = None
    frozen = None
    size_m = None
    if t is not None:
        k = t["kind"]
        if k == "self":
            lat, lon = op_lat, op_lon
            tgt_label = "ME"
        elif k == "named":
            lat, lon = ctx.point_lla(t["name"])
            tgt_label = t["name"].upper()
            pt = ctx.gazetteer.by_slug.get(_slug(t["name"]), {})
            size_m = t.get("size_m") or pt.get("area_m")
        elif k == "relative":
            blat, blon = ctx.point_lla(t["name"])
            off = t["offset"]
            lat, lon = _offset(blat, blon, CARDINAL_DEG[off["dir"]], off["dist_m"], ctx.origin)
            # "<NAME> <DIR> <dist>" keeps row A ≤490 px (the "200 m NW OF CP 3" form did not, C65)
            tgt_label = f"{t['name'].upper()} {off['dir']} {fmt_range(off['dist_m'])}"
        elif k == "clock_range":
            brg = bearing_from_clock(int(t["clock"]), float(heading))
            lat, lon = _offset(op_lat, op_lon, brg, float(t["range_m"]), ctx.origin)
            tgt_label = f"BRG {int(round(wrap360(brg))) % 360:03d} {fmt_range(t['range_m'])}"
        elif k == "grid":
            lat, lon = from_mgrs(t["mgrs"])
            tgt_label = "GRID"
            size_m = t.get("size_m")
        elif k == "teammate":
            tm = ctx.teammates.get(t["uid"])
            if tm is None:
                return _say_again("teammate")
            if verb == "follow" and float(tm.get("age_s", 0.0)) >= TEAMMATE_PLI_MAX_S:
                return Resolution(result="rejected", reason=FOLLOW_FRIENDLY_ONLY + " (PLI stale)")
            lat, lon = float(tm["lat"]), float(tm["lon"])
            tgt_label = t["uid"]
        elif k == "track":
            alias = t["track_alias"]
            if alias.startswith("the "):
                cls = alias[4:]
                hits = [a for a, tr in ctx.tracks.items() if tr.get("cls") == cls]
                if len(hits) != 1:
                    return _say_again("contact")  # only if unique (voice §2)
                alias = hits[0]
            tr = ctx.tracks.get(alias)
            if tr is None:
                return _say_again("contact")
            lat, lon = float(tr["lat"]), float(tr["lon"])
            frozen = tr.get("track_id")
            tgt_label = alias.upper()
        if k == "grid":
            mgrs = t["mgrs"]  # read back exactly what was spoken, never a round trip
        elif lat is not None:
            mgrs = to_mgrs(lat, lon, 5)

    steps: list[dict] = []
    if landed and verb in COMPOSE_TAKEOFF:
        steps.append({"verb": "takeoff", "params": {"alt_agl_m": alt}})
    sp: dict[str, Any] = {"alt_agl_m": alt}
    if verb in ("orbit", "observe"):
        sp["radius_m"] = float(params.get("radius_m", DEFAULT_ORBIT_R_M))
    if verb == "search":
        sp["size_m"] = float(size_m or DEFAULT_SEARCH_M)
    if verb == "follow":
        sp["standoff_m"] = float(params.get("standoff_m", DEFAULT_STANDOFF_M))
    if verb in ("rtl", "land"):
        sp = {}
    steps.append({"verb": verb, "params": sp})

    rows = readback_rows(asset, [s["verb"] for s in steps], verb, tgt_label, mgrs, sp, t)
    rt = None
    if lat is not None:
        rt = {"lat": lat, "lon": lon, "alt_agl_m": alt, "mgrs": mgrs, "label": tgt_label}
        if frozen is not None:
            rt["frozen_from_track"] = frozen
    spoken = f"{rows[0].replace('→', ',').replace(' + ', ' and ')}. Say confirm."
    return Resolution(result="ok", asset_id=asset, steps=steps, resolved_target=rt, rows=rows,
                      spoken=spoken)


def _slug(name: str) -> str:
    from .normalize import slugify

    return slugify(name)


def readback_rows(asset: str, step_verbs: list[str], verb: str, tgt_label: str, mgrs: str | None,
                  sp: dict, target: dict | None) -> list[str]:
    """Row A `<CALLSIGN> → <STEPS> <TARGET>`; row B `<MGRS-8> · <size/R> · ALT n m` (hud §3)."""
    callsign = "DRONE " + asset.removeprefix("drone")
    steps_txt = " + ".join(VERB_LABEL[v] for v in step_verbs)
    row_a = f"{callsign} → {steps_txt}" + (f" {tgt_label}" if tgt_label else "")
    parts: list[str] = []
    kind = (target or {}).get("kind")
    if kind == "track":
        parts.append("FIXED AT CONFIRM")
    elif kind == "teammate" and verb == "follow":
        parts.append("PLI")
    elif kind == "self":
        pass  # the operator moves; no fixed grid on the card (voice §4)
    elif mgrs:
        parts.append(mgrs8(mgrs))
    if verb == "search":
        parts.append(f"{int(sp['size_m'])} m sq")
    elif verb in ("orbit", "observe"):
        parts.append(f"R {int(sp['radius_m'])} m")
    elif verb == "follow":
        parts.append(f"STANDOFF {int(sp['standoff_m'])} m")
    if verb == "rtl":
        parts.append("LAND AT LAUNCH POINT")
    elif verb == "land":
        parts.append("AT CURRENT POSITION")
    else:
        parts.append(f"ALT {int(sp['alt_agl_m'])} m")
    return [row_a, " · ".join(parts)]


def scenario_cmd(intent: CommandIntent, res: Resolution) -> dict:
    """The vignette `cmd{asset, steps, target, ...}` form (sim §5, C87)."""
    p = intent.parsed
    t = p.target.model_dump(exclude_none=True) if p.target is not None else None
    out: dict[str, Any] = {"asset": res.asset_id, "steps": [s["verb"] for s in res.steps]}
    if t is not None:
        k = t["kind"]
        if k == "self":
            out["target"] = {"self": True}
        elif k == "named":
            out["target"] = {"named": t["name"]}
        elif k == "teammate":
            out["target"] = {"teammate": t["uid"]}
        elif k == "grid":
            out["target"] = {"grid": t["mgrs"]}
        elif k == "clock_range":
            out["target"] = {"clock": t["clock"], "range_m": t["range_m"]}
        elif k == "relative":
            out["target"] = {"relative": {"of": t["name"], **t["offset"]}}
        elif k == "track":
            out["target"] = {"track": t["track_alias"]}
    params = p.params.model_dump(exclude_none=True) if p.params is not None else {}
    for k2 in ("radius_m", "alt_agl_m", "standoff_m"):
        if k2 in params:
            v = params[k2]
            out[k2] = int(v) if float(v) == int(v) else v
    return out
