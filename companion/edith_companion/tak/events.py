"""One builder per row of the interfaces §7 entity table. Pure functions of their inputs and
`now_ms`, so golden XML fixtures are stable. `exercise=True` prefixes `remarks` with
``EXERCISE`` (C55); sim PLI uses `how=m-s`.
"""

from __future__ import annotations

import math

from edith_common.geo import bearing_enu_deg

from . import cot
from .cot import HOW_CONTROL, UNKNOWN_ERR, CotEvent

__all__ = ["STALE_S", "build_self", "build_teammate", "build_asset", "build_track", "build_lkp",
           "build_delete", "build_spi", "build_point", "build_ping", "build_pong",
           "track_type", "track_how", "remarks"]

STALE_S = {"self": 120, "teammate": 120, "asset": 30, "track": 300, "track_h": 900, "spi": 10,
           "point": 86400, "control": 20}

_AFF = {"unknown": "u", "hostile": "h", "neutral": "n", "friend": "f"}
_CLS = {"vehicle": "G-E-V", "person": "G"}


def remarks(text: str | None, exercise: bool) -> str | None:
    if not exercise:
        return text
    return cot.EXERCISE if not text else f"{cot.EXERCISE} {text}"


def _s(now_ms: int, key: str) -> int:
    return now_ms + STALE_S[key] * 1000


def build_self(companion: str, now_ms: int, lat: float, lon: float, hae: float, *,
               callsign: str = "VIKING 1-1", team: str = "Cyan", role: str = "Team Lead",
               course: float = 0.0, speed: float = 0.0, ce: float = 10.0,
               exercise: bool = True) -> CotEvent:
    return CotEvent(uid=cot.self_uid(companion), type="a-f-G-U-C",
                    how="m-s" if exercise else "m-g", time_ms=now_ms,
                    stale_ms=_s(now_ms, "self"), lat=lat, lon=lon, hae=hae, ce=ce,
                    callsign=callsign, group_name=team, group_role=role, course=course,
                    speed=speed, remarks=remarks("operator", exercise))


def build_teammate(n: int | str, now_ms: int, lat: float, lon: float, hae: float, *,
                   callsign: str, team: str = "Cyan", role: str = "Team Member",
                   course: float = 0.0, speed: float = 0.0, ce: float = 10.0) -> CotEvent:
    """Sim teammate PLI (always sim: m-s + EXERCISE)."""
    return CotEvent(uid=cot.teammate_uid(n), type="a-f-G-U-C", how="m-s", time_ms=now_ms,
                    stale_ms=_s(now_ms, "teammate"), lat=lat, lon=lon, hae=hae, ce=ce,
                    callsign=callsign, group_name=team, group_role=role, course=course,
                    speed=speed, remarks=remarks("sim teammate", True))


def build_asset(companion: str, now_ms: int, *, chip: str, callsign: str, lat: float,
                lon: float, hae: float, vel_n: float = 0.0, vel_e: float = 0.0,
                ce: float = 5.0, exercise: bool = True) -> CotEvent:
    course = bearing_enu_deg(vel_e, vel_n)
    return CotEvent(uid=cot.asset_uid(companion, chip), type="a-f-A-M-H-Q", how="m-g",
                    time_ms=now_ms, stale_ms=_s(now_ms, "asset"), lat=lat, lon=lon, hae=hae,
                    ce=ce, callsign=callsign, course=course, speed=math.hypot(vel_n, vel_e),
                    remarks=remarks(f"{callsign} own UAS", exercise))


def track_type(cls: str, affiliation: str = "unknown", affiliation_src: str = "machine") -> str:
    """`a-u-G-E-V` / `a-u-G`; a human reclassify swaps the affiliation letter. Raises KeyError
    for classes with no §7 row (`other`)."""
    aff = _AFF[affiliation] if affiliation_src == "human" else "u"
    return f"a-{aff}-{_CLS[cls]}"


def track_how(marked: bool, affiliation_src: str = "machine") -> str:
    return "h-e" if marked or affiliation_src == "human" else "m-f"


def build_track(companion: str, now_ms: int, *, track_id: str, cls: str, lat: float,
                lon: float, hae: float, ce: float, alias: str, conf: float,
                vel_e: float = 0.0, vel_n: float = 0.0, marked: bool = False,
                affiliation: str = "unknown", affiliation_src: str = "machine",
                uid: str | None = None, exercise: bool = True,
                note: str | None = None) -> CotEvent:
    how = track_how(marked, affiliation_src)
    stale = _s(now_ms, "track_h" if how == "h-e" else "track")
    text = note or f"{alias} {cls} conf {conf:.2f}"
    return CotEvent(uid=uid or cot.track_uid(companion, track_id),
                    type=track_type(cls, affiliation, affiliation_src), how=how, time_ms=now_ms,
                    stale_ms=stale, lat=lat, lon=lon, hae=hae, ce=ce, callsign=alias,
                    course=bearing_enu_deg(vel_e, vel_n),
                    speed=math.hypot(vel_e, vel_n), remarks=remarks(text, exercise))


def build_lkp(last: CotEvent, now_ms: int, last_seen_ms: int, exercise: bool = True) -> CotEvent:
    """One re-send of a MARKed (`h-e`) track on loss: same uid, `LKP <DTG>`, 900 s stale (C99)."""
    return last.with_(time_ms=now_ms, start_ms=None, stale_ms=_s(now_ms, "track_h"),
                      speed=0.0, remarks=remarks(f"LKP {cot.dtg(last_seen_ms)}", exercise))


def build_delete(target: CotEvent, now_ms: int, exercise: bool = True) -> CotEvent:
    """`t-x-d-d` + `<link relation=none>` + `<__forcedelete/>`, uid = target uid (C53). Its stale
    is the target's (it matters exactly as long as the target would still be live)."""
    return CotEvent(uid=target.uid, type="t-x-d-d", how=HOW_CONTROL, time_ms=now_ms,
                    stale_ms=max(target.stale_ms, _s(now_ms, "control")), lat=target.lat,
                    lon=target.lon, hae=target.hae, link_uid=target.uid, link_relation="none",
                    forcedelete=True, remarks=remarks(None, exercise))


def build_spi(companion: str, now_ms: int, *, chip: str, lat: float, lon: float, hae: float,
              exercise: bool = True) -> CotEvent:
    return CotEvent(uid=cot.spi_uid(companion, chip), type="b-m-p-s-p-i", how="m-g",
                    time_ms=now_ms, stale_ms=_s(now_ms, "spi"), lat=lat, lon=lon, hae=hae,
                    callsign=f"{chip} SPI", link_uid=cot.asset_uid(companion, chip),
                    link_relation="p-p", link_type="a-f-A-M-H-Q",
                    remarks=remarks(f"{chip} camera SPI", exercise))


def build_point(name: str, now_ms: int, *, lat: float, lon: float, hae: float,
                text: str | None = None, exercise: bool = True) -> CotEvent:
    return CotEvent(uid=cot.point_uid(name), type="b-m-p-w", how="h-e", time_ms=now_ms,
                    stale_ms=_s(now_ms, "point"), lat=lat, lon=lon, hae=hae, callsign=name,
                    remarks=remarks(text or name, exercise))


def build_ping(companion: str, now_ms: int, exercise: bool = True) -> CotEvent:
    return CotEvent(uid=cot.ping_uid(companion), type="t-x-c-t", how=HOW_CONTROL,
                    time_ms=now_ms, stale_ms=_s(now_ms, "control"), ce=UNKNOWN_ERR,
                    remarks=remarks(None, exercise))


def build_pong(ping: CotEvent, now_ms: int) -> CotEvent:
    """What the fake router answers (same uid as the ping)."""
    return CotEvent(uid=ping.uid, type="t-x-c-t-r", how=HOW_CONTROL, time_ms=now_ms,
                    stale_ms=_s(now_ms, "control"))
