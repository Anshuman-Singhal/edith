"""Gate checks (PLAN §3.4). Run at proposal time and again immediately before dispatch."""

from __future__ import annotations

from dataclasses import dataclass

from edith_common.geo import range_m
from edith_common.models import Check

from .ports import Draft, WorldView

__all__ = ["GateConfig", "check", "point_in_polygon", "MOVING_VERBS"]

MOVING_VERBS = frozenset({"goto", "orbit", "observe", "search", "follow"})


@dataclass(frozen=True)
class GateConfig:
    ao_polygon: tuple[tuple[float, float], ...] | None = None        # (lat, lon) vertices
    geofence_polygon: tuple[tuple[float, float], ...] | None = None
    alt_min_m: float = 30.0
    alt_max_m: float = 120.0
    max_from_home_m: float = 1_500.0
    battery_min_pct: float = 30.0
    track_max_age_ms: int = 30_000
    orbit_radius_min_m: float = 30.0
    orbit_radius_max_m: float = 300.0
    follow_pli_max_age_ms: int = 30_000
    follow_standoff_min_m: float = 30.0


def point_in_polygon(lat: float, lon: float, poly) -> bool:
    inside = False
    n = len(poly)
    for i in range(n):
        y1, x1 = poly[i]
        y2, x2 = poly[(i + 1) % n]
        if (y1 > lat) != (y2 > lat):
            x = x1 + (lat - y1) * (x2 - x1) / (y2 - y1)
            if lon < x:
                inside = not inside
    return inside


def _c(name: str, ok: bool, msg: str = "") -> Check:
    return Check(name=name, **{"pass": bool(ok)}, msg=msg if not ok else "")


def check(d: Draft, world: WorldView, cfg: GateConfig, now_ms: int) -> list[Check]:
    """All gate checks for `d`. A proposal may be shown/dispatched only if every check passes."""
    out: list[Check] = []
    a = world.asset(d.asset_id)
    if a is None:
        return [_c("asset", False, "UNKNOWN ASSET")]
    verbs = [s.verb for s in d.steps]
    t = d.resolved_target
    pts = list(d.area) if d.area else [(t.lat, t.lon)]
    main = verbs[-1]
    if main in MOVING_VERBS or main == "takeoff":
        if cfg.ao_polygon is not None:
            out.append(_c("ao", all(point_in_polygon(la, lo, cfg.ao_polygon) for la, lo in pts),
                          "OUTSIDE AO"))
        if cfg.geofence_polygon is not None:
            out.append(_c("geofence", all(point_in_polygon(la, lo, cfg.geofence_polygon)
                                          for la, lo in pts), "OUTSIDE FENCE"))
        alts = [float(s.params["alt_agl_m"]) for s in d.steps if "alt_agl_m" in s.params]
        alts.append(float(t.alt_agl_m))
        out.append(_c("altitude", all(cfg.alt_min_m <= x <= cfg.alt_max_m for x in alts),
                      f"ALT {cfg.alt_min_m:.0f}-{cfg.alt_max_m:.0f} m"))
        home = world.home(d.asset_id)
        if home is None:                     # never measure from a guess (SAF-13)
            out.append(_c("range_home", False, "HOME UNKNOWN"))
        else:
            far = max(range_m(home[0], home[1], la, lo) for la, lo in pts)
            out.append(_c("range_home", far <= cfg.max_from_home_m,
                          f"> {cfg.max_from_home_m:.0f} m FROM HOME"))
        out.append(_c("battery", a.battery_pct >= cfg.battery_min_pct,
                      f"BATT {a.battery_pct:.0f}%"))
    out.append(_c("link", a.link.state == "ok", f"LINK {a.link.state.upper()}"))
    for s in d.steps:
        if s.verb in ("orbit", "observe"):
            r = float(s.params.get("radius_m", 100.0))
            out.append(_c("radius", cfg.orbit_radius_min_m <= r <= cfg.orbit_radius_max_m,
                          f"RADIUS {cfg.orbit_radius_min_m:.0f}-{cfg.orbit_radius_max_m:.0f} m"))
    if main == "observe" and d.track_id is not None:
        tr = world.track(d.track_id)
        ok = tr is not None and now_ms - tr.last_seen_ms < cfg.track_max_age_ms
        out.append(_c("track_age", ok, "CONTACT STALE"))
    if main == "follow":
        tm = world.teammate(d.follow_uid) if d.follow_uid else None
        ok = tm is not None and now_ms - tm.ts_ms < cfg.follow_pli_max_age_ms
        out.append(_c("follow_pli", ok, "FRIENDLY PLI STALE"))
        so = float(d.steps[-1].params.get("standoff_m", cfg.follow_standoff_min_m))
        out.append(_c("standoff", so >= cfg.follow_standoff_min_m, "STANDOFF < 30 m"))
    # verb valid in current state (C09)
    if a.landed:
        if main in MOVING_VERBS:
            ok = verbs[0] == "takeoff" or (main == "search" and "takeoff" in verbs)
            out.append(_c("state", ok, "LANDED: TAKEOFF NOT COMPOSED"))
        elif main in ("rtl", "land"):
            out.append(_c("state", False, "ALREADY LANDED"))
    else:
        out.append(_c("state", "takeoff" not in verbs, "ALREADY AIRBORNE"))
    return out
