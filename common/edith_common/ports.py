"""Every port in interfaces §5 (C77). `port(name, i)` adds the per-instance offset `i` and
`EDITH_PORT_BASE` (int env, default 0) so parallel test runs don't collide.

`random_base()` hands a test run one of `TEST_BASES`, reserved for the calling process with an
exclusive `flock` under the user's temp dir (released when the process exits, even on a crash).
The bases are multiples of `BASE_STRIDE` chosen so no two of them (nor base 0) have a port in
common, so concurrent runs on one machine never share a port."""

from __future__ import annotations

import fcntl
import os
import random
import tempfile
from pathlib import Path
from typing import IO

__all__ = ["PORTS", "PER_INSTANCE", "TAK_MCAST_GROUP", "MAX_BASE", "TEST_BASES", "footprint",
           "lock_dir", "port", "port_base", "random_base"]

WS = 7400                  # TCP/WS companion /v1/ws
HTTP = 7401                # TCP/HTTP companion /healthz /metrics god-view /ui/touch
SHAPER_FROM_VEHICLE = 14540  # +i UDP linkshaper binds; PX4/Mock i sends (vehicle -> shaper)
VEHICLE = 14580            # +i UDP PX4/Mock binds; linkshaper sends (shaper -> vehicle)
COMPANION_MAVLINK = 14740  # +i UDP companion udpin (sysid 245); linkshaper sends
TRUTH_TAP = 14640          # +i UDP simd (cameras + gt) binds; linkshaper unimpaired copy
GCS_RESERVED = 14550       # UDP must be free (doctor fails if bound)
RTP_VIDEO = 5600           # +i UDP/RTP companion FrameSource; camera i sends
FRAME_META = 5700          # +i UDP companion; camera i sends FrameMeta sidecar
DETECTIONS = 5800          # +i UDP companion OffloadDetector; gt_detector / offload sends
MESH_EMU_COMPANION = 16968  # UDP companion binds (mesh-emu CoT)
MESH_EMU_SHAPER = 16969    # UDP linkshaper `tak` binds (mesh-emu CoT)
COT_ROUTER_UDP = 18088     # UDP fake CoT router fan-out
COT_ROUTER_TCP = 18087     # TCP fake CoT router (companion --tak tcp)
TAK_MCAST = 6969           # UDP multicast field mesh (group below)
TAK_MCAST_GROUP = "239.2.3.1"
OTS_PLAIN = 8087
OTS_TLS = 8089
OTS_WEB = 8080

PORTS: dict[str, int] = {
    "ws": WS,
    "http": HTTP,
    "shaper_from_vehicle": SHAPER_FROM_VEHICLE,
    "vehicle": VEHICLE,
    "companion_mavlink": COMPANION_MAVLINK,
    "truth_tap": TRUTH_TAP,
    "gcs_reserved": GCS_RESERVED,
    "rtp_video": RTP_VIDEO,
    "frame_meta": FRAME_META,
    "detections": DETECTIONS,
    "mesh_emu_companion": MESH_EMU_COMPANION,
    "mesh_emu_shaper": MESH_EMU_SHAPER,
    "cot_router_udp": COT_ROUTER_UDP,
    "cot_router_tcp": COT_ROUTER_TCP,
    "tak_mcast": TAK_MCAST,
    "ots_plain": OTS_PLAIN,
    "ots_tls": OTS_TLS,
    "ots_web": OTS_WEB,
}

PER_INSTANCE = frozenset(
    {"shaper_from_vehicle", "vehicle", "companion_mavlink", "truth_tap", "rtp_video",
     "frame_meta", "detections"}
)
MAX_INSTANCES = 10  # per-instance ranges are 10 wide before they would overlap a neighbour
MAX_BASE = 65535 - max(PORTS.values()) - MAX_INSTANCES  # every port(name, i, base) fits
_EPHEMERAL_LO = 32768  # Linux ephemeral range starts here; random test bases stay below it


def port_base() -> int:
    v = os.environ.get("EDITH_PORT_BASE", "")
    return int(v) if v.strip() else 0


def port(name: str, i: int = 0, base: int | None = None) -> int:
    """Port for `name` (a key of PORTS), instance `i`, plus EDITH_PORT_BASE (or `base`)."""
    try:
        p = PORTS[name]
    except KeyError:
        raise KeyError(f"unknown port {name!r}; known: {sorted(PORTS)}") from None
    if i:
        if name not in PER_INSTANCE:
            raise ValueError(f"port {name!r} is not per-instance")
        if not 0 <= i < MAX_INSTANCES:
            raise ValueError(f"instance {i} out of range 0..{MAX_INSTANCES - 1}")
    b = port_base() if base is None else base
    if not 0 <= b <= MAX_BASE:
        raise ValueError(f"EDITH_PORT_BASE {b} pushes {name} to {p + i + b}: the base must be "
                         f"0..{MAX_BASE} so every port stays <= 65535")
    return p + i + b


def footprint(base: int = 0) -> frozenset[int]:
    """Every port a run at `base` may bind or send to."""
    return frozenset(p + i + base for name, p in PORTS.items()
                     for i in range(MAX_INSTANCES if name in PER_INSTANCE else 1))


BASE_STRIDE = 87  # found by search: the longest run of multiples that are no port difference


def _test_bases() -> tuple[int, ...]:
    """Multiples k·BASE_STRIDE >= 1000, for k = 1, 2, ... while k·BASE_STRIDE is not the
    difference of two of our ports (so the sets of any two bases, and of base 0, are disjoint)
    and the highest port stays below the Linux ephemeral range (an outgoing connection never
    holds one of ours)."""
    fp = footprint()
    deltas = {a - b for a in fp for b in fp if a > b}
    hi = min(MAX_BASE, _EPHEMERAL_LO - 1 - max(fp))
    out, b = [], BASE_STRIDE
    while b <= hi and b not in deltas:
        if b >= 1000:
            out.append(b)
        b += BASE_STRIDE
    return tuple(out)


TEST_BASES = _test_bases()
_held: dict[int, IO] = {}  # base -> its open, flocked lock file (this process holds the base)


def lock_dir() -> Path:
    d = Path(tempfile.gettempdir()) / f"edith-ports-{os.getuid()}"
    d.mkdir(mode=0o700, exist_ok=True)
    return d


def random_base(rng: random.Random | None = None) -> int:
    """A port base for one test run, reserved for this process until it exits. Bases from
    concurrent calls (any process of this user) never share a port; raises RuntimeError when
    every base is held."""
    d = lock_dir()
    order = [b for b in TEST_BASES if b not in _held]
    (rng or random).shuffle(order)
    for b in order:
        f = open(d / f"{b}.lock", "a")  # noqa: SIM115 - held open until the process exits
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            continue
        _held[b] = f
        return b
    raise RuntimeError(f"all {len(TEST_BASES)} test port bases are held (locks in {d})")
