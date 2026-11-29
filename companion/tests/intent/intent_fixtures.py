"""Shared helpers for the intent tests (imported by the test modules in this directory)."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

import yaml
from edith_common.geo import Origin, enu_to_lla
from edith_common.paths import repo_root
from edith_companion.intent import Gazetteer, ParseContext
from edith_companion.intent.resolver import ResolveContext

HERE = Path(__file__).parent
FIX = HERE / "fixtures"
REPO = repo_root()
HEADING_DEG = 2.0  # operator heading snapshot used by the voice §4 examples (2 o'clock -> 062)


@cache
def scenario() -> dict:
    return yaml.safe_load((FIX / "scenario_fixture.yaml").read_text())


def origin(sc: dict | None = None) -> Origin:
    o = (sc or scenario())["origin"]
    return Origin(o["lat"], o["lon"], o.get("alt_msl", 0.0), o.get("geoid_n_m", 0.0))


def enu(e: float, n: float, sc: dict | None = None) -> tuple[float, float]:
    lat, lon, _ = enu_to_lla(e, n, 0.0, origin(sc))
    return float(lat), float(lon)


@cache
def gazetteer() -> Gazetteer:
    return Gazetteer.from_scenario(scenario())


def parse_ctx() -> ParseContext:
    op = scenario()["operator"]["path"][0]
    return ParseContext(gazetteer=gazetteer(), heading_snapshot_deg=HEADING_DEG,
                        operator_pos=enu(op["e"], op["n"]))


def resolve_ctx(landed: dict[str, bool] | None = None) -> ResolveContext:
    sc = scenario()
    op = sc["operator"]["path"][0]
    teammates = {}
    for tm in sc["teammates"]:
        p0 = tm["path"][0]
        lat, lon = enu(p0["e"], p0["n"])
        teammates[tm["callsign"]] = {"lat": lat, "lon": lon, "age_s": 2.0, "uid": tm["uid"]}
    vlat, vlon = enu(60, 300)
    plat, plon = enu(-70, 220)
    tracks = {"contact 3": {"track_id": "trk-0003", "cls": "vehicle", "lat": vlat, "lon": vlon}}
    tracks.update({f"contact {i}": {"track_id": f"trk-{i:04d}", "cls": "other", "lat": vlat, "lon": vlon}
                   for i in range(1, 13) if i not in (3, 4)})
    tracks["contact 4"] = {"track_id": "trk-0004", "cls": "person", "lat": plat, "lon": plon}
    assets = {f"drone{i}": {"landed": (landed or {}).get(f"drone{i}", False)} for i in range(1, 5)}
    return ResolveContext(origin=origin(), operator_pos=enu(op["e"], op["n"]),
                          heading_snapshot_deg=HEADING_DEG, gazetteer=gazetteer(),
                          teammates=teammates, tracks=tracks, assets=assets)


def load_jsonl(name: str) -> list[dict]:
    p = FIX / name
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()]
