"""CoT build / parse (interfaces §7). TAK Protocol v0 XML out; v0 XML + v1 mesh protobuf in.

`to_xml` is deterministic (fixed attribute order and float formats) so golden fixtures are
byte-stable. `parse` accepts XML or a TAK v1 mesh frame (``0xBF 0x01 0xBF`` + protobuf, via the
optional `takproto` extra). This module is pure: no sockets, no clocks.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from xml.sax.saxutils import escape, quoteattr

__all__ = [
    "CotEvent", "to_xml", "parse", "parse_xml", "parse_mesh_v1", "fmt_time", "parse_time",
    "dtg", "MESH_V1_HEADER", "EXERCISE", "UNKNOWN_ERR", "HOW_CONTROL",
    "self_uid", "teammate_uid", "asset_uid", "track_uid", "spi_uid", "point_uid", "ping_uid",
    "is_live_type",
]

MESH_V1_HEADER = b"\xbf\x01\xbf"
EXERCISE = "EXERCISE"
UNKNOWN_ERR = 9999999.0
HOW_CONTROL = "h-g-i-g-o"
_MON = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")


# ---------------------------------------------------------------- uids (§7 table)
def self_uid(companion: str) -> str:
    return f"EDITH-{companion}-self"


def teammate_uid(n: int | str) -> str:
    return f"EDITH-SIM-tm-{n}"


def asset_uid(companion: str, chip: str) -> str:
    """`chip` is "D1".."D9"."""
    return f"EDITH-{companion}-{chip}"


def track_uid(companion: str, track_id: str) -> str:
    return f"EDITH-{companion}-trk-{track_id}"


def spi_uid(companion: str, chip: str) -> str:
    return f"EDITH-{companion}-{chip}-spi"


def point_uid(name: str) -> str:
    return "EDITH-POINT-" + "-".join(name.split())


def ping_uid(companion: str) -> str:
    return f"EDITH-{companion}-ping"


def is_live_type(cot_type: str) -> bool:
    """Types that put something on a map (not delete / ping / pong)."""
    return not cot_type.startswith("t-")


# ---------------------------------------------------------------- time
def fmt_time(ms: int) -> str:
    """Epoch ms → ``2026-11-26T12:00:00.000Z``."""
    dt = datetime.fromtimestamp(ms // 1000, tz=UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + f".{ms % 1000:03d}Z"


def parse_time(s: str) -> int:
    """CoT time string → epoch ms (fraction optional, any number of digits)."""
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1]
    frac = 0
    if "." in s:
        s, f = s.split(".", 1)
        frac = int((f + "000")[:3])
    dt = datetime.strptime(s, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)
    return int(dt.timestamp()) * 1000 + frac


def dtg(ms: int) -> str:
    """Military date-time group, e.g. ``261205Z NOV 26`` (used by `LKP <DTG>` remarks)."""
    dt = datetime.fromtimestamp(ms / 1000, tz=UTC)
    return f"{dt:%d%H%M}Z {_MON[dt.month - 1]} {dt:%y}"


# ---------------------------------------------------------------- event
@dataclass(frozen=True)
class CotEvent:
    uid: str
    type: str
    how: str
    time_ms: int
    stale_ms: int
    start_ms: int | None = None          # defaults to time_ms
    lat: float = 0.0
    lon: float = 0.0
    hae: float = 0.0
    ce: float = UNKNOWN_ERR
    le: float = UNKNOWN_ERR
    callsign: str | None = None
    group_name: str | None = None
    group_role: str | None = None
    course: float | None = None
    speed: float | None = None
    remarks: str | None = None
    link_uid: str | None = None
    link_relation: str | None = None
    link_type: str | None = None
    forcedelete: bool = False
    extra: dict = field(default_factory=dict, compare=False)  # parse-side leftovers

    @property
    def start(self) -> int:
        return self.time_ms if self.start_ms is None else self.start_ms

    def with_(self, **kw) -> CotEvent:
        return replace(self, **kw)


def _f(x: float, nd: int) -> str:
    return f"{x:.{nd}f}"


def to_xml(ev: CotEvent) -> str:
    """Deterministic TAK Protocol v0 XML (one line per element, no trailing newline)."""
    a = quoteattr
    out = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        f'<event version="2.0" uid={a(ev.uid)} type={a(ev.type)} how={a(ev.how)} '
        f'time="{fmt_time(ev.time_ms)}" start="{fmt_time(ev.start)}" '
        f'stale="{fmt_time(ev.stale_ms)}">',
        f'<point lat="{_f(ev.lat, 7)}" lon="{_f(ev.lon, 7)}" hae="{_f(ev.hae, 1)}" '
        f'ce="{_f(ev.ce, 1)}" le="{_f(ev.le, 1)}"/>',
        "<detail>",
    ]
    if ev.callsign is not None:
        out.append(f"<contact callsign={a(ev.callsign)}/>")
    if ev.group_name is not None:
        out.append(f"<__group name={a(ev.group_name)} role={a(ev.group_role or '')}/>")
    if ev.course is not None or ev.speed is not None:
        out.append(f'<track course="{_f(ev.course or 0.0, 1)}" speed="{_f(ev.speed or 0.0, 2)}"/>')
    if ev.link_uid is not None:
        t = f" type={a(ev.link_type)}" if ev.link_type else ""
        out.append(f"<link uid={a(ev.link_uid)} relation={a(ev.link_relation or 'none')}{t}/>")
    if ev.forcedelete:
        out.append("<__forcedelete/>")
    if ev.remarks is not None:
        out.append(f"<remarks>{escape(ev.remarks)}</remarks>")
    out += ["</detail>", "</event>"]
    return "\n".join(out)


# ---------------------------------------------------------------- parse
def _detail_fields(detail: ET.Element | None) -> dict:
    d: dict = {}
    if detail is None:
        return d
    if (c := detail.find("contact")) is not None and c.get("callsign"):
        d["callsign"] = c.get("callsign")
    if (g := detail.find("__group")) is not None:
        d["group_name"], d["group_role"] = g.get("name"), g.get("role")
    if (t := detail.find("track")) is not None:
        if t.get("course"):
            d["course"] = float(t.get("course"))
        if t.get("speed"):
            d["speed"] = float(t.get("speed"))
    if (lk := detail.find("link")) is not None:
        d["link_uid"], d["link_relation"] = lk.get("uid"), lk.get("relation")
        d["link_type"] = lk.get("type")
    if detail.find("__forcedelete") is not None:
        d["forcedelete"] = True
    if (r := detail.find("remarks")) is not None:
        d["remarks"] = r.text or ""
    return d


def parse_xml(raw: bytes | str) -> CotEvent:
    root = ET.fromstring(raw)
    if root.tag != "event":
        raise ValueError(f"not a CoT event: <{root.tag}>")
    pt = root.find("point")
    p = {} if pt is None else pt.attrib

    def num(k: str, dflt: float) -> float:
        return float(p[k]) if p.get(k) not in (None, "") else dflt

    return CotEvent(
        uid=root.get("uid", ""), type=root.get("type", ""), how=root.get("how", ""),
        time_ms=parse_time(root.get("time")), start_ms=parse_time(root.get("start") or root.get("time")),
        stale_ms=parse_time(root.get("stale")),
        lat=num("lat", 0.0), lon=num("lon", 0.0), hae=num("hae", 0.0),
        ce=num("ce", UNKNOWN_ERR), le=num("le", UNKNOWN_ERR),
        **_detail_fields(root.find("detail")),
    )


def parse_mesh_v1(raw: bytes) -> CotEvent:
    """TAK Protocol v1 mesh frame → CotEvent. Needs the optional `takproto` extra."""
    if raw[:3] != MESH_V1_HEADER:
        raise ValueError("not a TAK v1 mesh frame")
    import takproto  # optional extra (pyproject `tak`)

    msg = takproto.parse_proto(bytearray(raw))
    if msg is None:
        raise ValueError("takproto could not parse the frame")
    e = msg.cotEvent
    d = e.detail
    extra = {}
    if d.xmlDetail:
        try:
            extra = _detail_fields(ET.fromstring(f"<detail>{d.xmlDetail}</detail>"))
        except ET.ParseError:
            extra = {}
    if d.HasField("contact") and d.contact.callsign:
        extra["callsign"] = d.contact.callsign
    if d.HasField("group"):
        extra["group_name"], extra["group_role"] = d.group.name, d.group.role
    if d.HasField("track"):
        extra["course"], extra["speed"] = d.track.course, d.track.speed
    return CotEvent(
        uid=e.uid, type=e.type, how=e.how, time_ms=int(e.sendTime),
        start_ms=int(e.startTime or e.sendTime), stale_ms=int(e.staleTime),
        lat=e.lat, lon=e.lon, hae=e.hae, ce=e.ce, le=e.le, **extra,
    )


def parse(raw: bytes | str) -> CotEvent:
    """XML or TAK v1 mesh frame."""
    if isinstance(raw, (bytes, bytearray)) and bytes(raw[:3]) == MESH_V1_HEADER:
        return parse_mesh_v1(bytes(raw))
    return parse_xml(raw)
