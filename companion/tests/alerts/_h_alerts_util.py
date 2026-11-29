"""Builders for alert-engine tests (WS-H)."""

from __future__ import annotations

from edith_common import geo
from edith_common.models import Alert, HudEvent, Track

T0 = 1_795_000_000_000
ORIGIN = geo.SCENARIO_ORIGIN


def track(tid: str, e: float = 0.0, n: float = 300.0, cls: str = "vehicle", **kw) -> Track:
    lat, lon, _ = geo.enu_to_lla(e, n, 0.0, ORIGIN)
    d = dict(track_id=tid, alias=f"contact {tid}", cls=cls, conf=0.8, hits=4, window=5,
             geo={"lat": lat, "lon": lon, "ce_m": 12.0}, vel={"e_mps": 0.0, "n_mps": 0.0},
             geo_quality="metric", first_seen_ms=T0, last_seen_ms=T0, source_assets=["drone1"],
             status="confirmed", novelty=1.0, affiliation="unknown", affiliation_src="machine",
             cot_uid=f"EDITH-c-trk-{tid}", det_ids=["d1"])
    d.update(kw)
    return Track(**d)


def alert(aid: str, tid: str | None = "t1", tier: str = "caution", prox: float = 0.5,
          now: int = T0, kind: str | None = None, rng: float | None = 300.0,
          asset: str | None = None, label: str | None = None) -> Alert:
    ref = {"asset_id": asset} if asset else {"track_id": tid}
    warning = tier == "warning"
    return Alert(
        alert_id=aid, tier=tier, score=0.0,
        kind=kind or ("contact_close" if warning and not asset else
                      "link_lost" if asset else "new_contact"),
        label=label or ("D2 LINK" if asset else "VEHICLE"), ref=ref,
        bearing_deg=None if asset else 10.0, range_m=None if asset else rng, ce_m=None,
        row2="DRONE 1 · UNKNOWN · 1 s",
        actions=["details"] if asset else ["watch", "mark", "dismiss"],
        gesture_dismiss=not warning,
        signals={"conf": 0.8, "novelty": 1.0, "proximity": prox, "closing": 0.0,
                 "recency": 1.0, "class_w": 1.0, "aoi": 0.0},
        created_ms=now, expires_ms=now + 600_000)


def shown(eng, now: int) -> None:
    """Act as the glasses: acknowledge whatever the engine currently displays."""
    v = eng.view(now)
    if v.current is not None:
        eng.on_hud_event(HudEvent(kind="alert_shown", ref=v.current.alert_id, ts_ms=now), now)
