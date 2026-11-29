"""Golden XML for every interfaces §7 table row, plus inbound XML and TAK v1 mesh fixtures.
Regenerate with EDITH_UPDATE_GOLDEN=1 (then review the diff)."""

from __future__ import annotations

import base64
import os
from pathlib import Path

import pytest
from _tak_helpers import T0
from edith_common.geo import SCENARIO_ORIGIN, enu_to_lla, hae_m

from edith_companion.tak import cot
from edith_companion.tak import events as E
from edith_companion.tak.guard import Provenance, ScopeGuard
from edith_companion.tak.service import to_teammate

FIX = Path(__file__).parent / "fixtures"
C = "companion-01"
UPDATE = os.environ.get("EDITH_UPDATE_GOLDEN") == "1"


def _ll(e, n):
    lat, lon, alt = enu_to_lla(e, n, 0.0, SCENARIO_ORIGIN)
    return round(lat, 7), round(lon, 7), hae_m(alt, SCENARIO_ORIGIN)


def _rows():
    lat, lon, hae = _ll(-20, -15)
    tlat, tlon, thae = _ll(-120, 40)
    vlat, vlon, vhae = _ll(60, 300)
    plat, plon, phae = _ll(-70, 220)
    trk = dict(lat=vlat, lon=vlon, hae=vhae, ce=12.0)
    person = E.build_track(C, T0, track_id="3", cls="person", lat=plat, lon=plon, hae=phae,
                           ce=9.0, alias="contact 3", conf=0.71)
    marked = E.build_track(C, T0, track_id="4", cls="vehicle", alias="contact 4", conf=0.88,
                           vel_e=1.0, vel_n=1.0, marked=True, affiliation_src="human", **trk)
    return {
        # name: (event, provenance)
        "self": (E.build_self(C, T0, lat, lon, hae, course=45.0, speed=0.5), Provenance("self")),
        "teammate_sim": (E.build_teammate(2, T0, tlat, tlon, thae, callsign="VIKING 1-2",
                                          course=45.0, speed=0.24), Provenance("self")),
        "own_quad": (E.build_asset(C, T0, chip="D1", callsign="DRONE 1", lat=lat, lon=lon,
                                   hae=hae + 60, vel_n=3.0, vel_e=4.0), Provenance("asset")),
        "machine_vehicle": (E.build_track(C, T0, track_id="4", cls="vehicle", alias="contact 4",
                                          conf=0.88, vel_e=1.0, vel_n=1.0, **trk),
                            Provenance("track", "machine", None, "4")),
        "machine_person": (person, Provenance("track", "machine", None, "3")),
        "human_mark": (marked, Provenance("track", "human", None, "4")),
        "human_mark_lkp": (E.build_lkp(marked, T0 + 60_000, T0 + 55_000),
                           Provenance("track", "human", None, "4")),
        "human_reclassify": (E.build_track(C, T0, track_id="4", cls="vehicle", alias="contact 4",
                                           conf=0.88, affiliation="hostile",
                                           affiliation_src="human", **trk),
                             Provenance("track", "human", None, "4")),
        "camera_spi": (E.build_spi(C, T0, chip="D1", lat=vlat, lon=vlon, hae=vhae),
                       Provenance("spi")),
        "nai_point": (E.build_point("NAI 1", T0, lat=vlat, lon=vlon, hae=vhae),
                      Provenance("point")),
        "delete": (E.build_delete(person, T0 + 5_000), Provenance("delete", "machine", None, "3")),
        "ping": (E.build_ping(C, T0), Provenance("ping")),
        "pong": (E.build_pong(E.build_ping(C, T0), T0 + 10), Provenance("ping")),
    }


ROWS = _rows()


@pytest.mark.parametrize("name", sorted(ROWS))
def test_golden_xml(name):
    ev, prov = ROWS[name]
    xml = cot.to_xml(ev)
    p = FIX / f"golden_{name}.xml"
    if UPDATE:
        p.write_text(xml + "\n")
    assert xml + "\n" == p.read_text(), f"golden mismatch for {name}"
    assert ScopeGuard().check(ev, prov) is None, name
    back = cot.parse_xml(xml)
    assert (back.uid, back.type, back.how, back.time_ms, back.stale_ms) == \
        (ev.uid, ev.type, ev.how, ev.time_ms, ev.stale_ms)
    assert back.remarks is None or back.remarks.startswith("EXERCISE")  # all fixtures are sim


def test_table_specifics():
    r = {k: v[0] for k, v in ROWS.items()}
    assert (r["self"].type, r["self"].how, r["self"].uid) == ("a-f-G-U-C", "m-s", "EDITH-companion-01-self")
    assert r["self"].stale_ms - T0 == 120_000
    assert (r["teammate_sim"].uid, r["teammate_sim"].how) == ("EDITH-SIM-tm-2", "m-s")
    assert (r["own_quad"].type, r["own_quad"].uid) == ("a-f-A-M-H-Q", "EDITH-companion-01-D1")
    assert r["own_quad"].stale_ms - T0 == 30_000 and r["own_quad"].course == pytest.approx(53.13, abs=0.01)
    assert (r["machine_vehicle"].type, r["machine_vehicle"].how) == ("a-u-G-E-V", "m-f")
    assert r["machine_vehicle"].stale_ms - T0 == 300_000
    assert (r["machine_person"].type, r["machine_person"].uid) == ("a-u-G", "EDITH-companion-01-trk-3")
    assert (r["human_mark"].type, r["human_mark"].how) == ("a-u-G-E-V", "h-e")
    assert r["human_mark"].stale_ms - T0 == 900_000
    lkp = r["human_mark_lkp"]
    assert lkp.uid == r["human_mark"].uid and lkp.remarks == "EXERCISE LKP 181107Z NOV 26"
    assert r["human_reclassify"].type == "a-h-G-E-V"
    assert (r["camera_spi"].type, r["camera_spi"].uid) == ("b-m-p-s-p-i", "EDITH-companion-01-D1-spi")
    assert r["nai_point"].uid == "EDITH-POINT-NAI-1"
    d = r["delete"]
    assert (d.type, d.how, d.uid, d.link_uid, d.link_relation, d.forcedelete) == \
        ("t-x-d-d", "h-g-i-g-o", r["machine_person"].uid, r["machine_person"].uid, "none", True)
    assert "<__forcedelete/>" in cot.to_xml(d)
    assert (r["ping"].type, r["pong"].type, r["pong"].uid) == ("t-x-c-t", "t-x-c-t-r", "EDITH-companion-01-ping")


def test_inbound_xml_fixture():
    ev = cot.parse((FIX / "inbound_atak_pli.xml").read_bytes())
    tp = to_teammate(ev, "mesh")
    assert tp is not None and tp.callsign == "VIKING 1-4" and tp.source == "mesh"
    assert tp.team == "Cyan" and tp.course_deg == pytest.approx(270.0)


def test_inbound_takproto_v1_mesh_fixture():
    pytest.importorskip("takproto")
    p = FIX / "inbound_mesh_v1.b64"
    if UPDATE:
        import takproto

        frame = takproto.xml2proto((FIX / "inbound_atak_pli.xml").read_text().replace(
            "ANDROID-5c1e9f0a7d", "ANDROID-v1mesh01"))
        p.write_text(base64.b64encode(bytes(frame)).decode() + "\n")
    raw = base64.b64decode(p.read_text())
    assert raw[:3] == cot.MESH_V1_HEADER
    ev = cot.parse(raw)
    assert (ev.uid, ev.type, ev.how) == ("ANDROID-v1mesh01", "a-f-G-U-C", "m-g")
    assert ev.lat == pytest.approx(40.0712, abs=1e-6) and ev.callsign == "VIKING 1-4"
    tp = to_teammate(ev, "mesh")
    assert tp.uid == "ANDROID-v1mesh01" and tp.speed_mps == pytest.approx(1.2)
    assert tp.ts_ms == cot.parse_time("2026-11-26T15:00:00.000Z")


def test_time_and_dtg():
    assert cot.fmt_time(T0) == "2026-11-18T11:06:40.000Z"
    assert cot.parse_time(cot.fmt_time(T0 + 7)) == T0 + 7
    assert cot.parse_time("2026-11-18T11:06:40Z") == T0
    assert cot.dtg(T0) == "181106Z NOV 26"
