"""Run a MockVehicle as a UDP process on ScaledClock (interfaces §5 ports).

The vehicle binds ``vehicle`` (14580+i) and sends to ``shaper_from_vehicle`` (14540+i). Without
a linkshaper, point ``--send-port`` at the companion's 14740+i instead.

Failsafe deadlines are evaluated at a packet's kernel arrival time (``SO_TIMESTAMPNS``, sim §2),
so a starved thread does not turn an in-time heartbeat into a spurious DLL hold. Where the
kernel gives no timestamp, processing time is used (late by at most the thread's stall).
"""

from __future__ import annotations

import argparse
import logging
import math
import socket
import struct
import sys
import threading

from edith_common.clock import ScaledClock
from edith_common.geo import SCENARIO_ORIGIN, Origin
from edith_common.ports import port

from edith_sim.mock.vehicle import MockVehicle
from edith_sim.profile import load_profile

log = logging.getLogger("edith.sim.mock")
# Linux SO_TIMESTAMPNS (Python does not export it); a struct timespec in the ancillary data
_SO_TIMESTAMPNS = getattr(socket, "SO_TIMESTAMPNS", 35 if sys.platform == "linux" else None)
_TS = struct.Struct("@qq")


class UdpMock:
    def __init__(self, vehicle: MockVehicle, clock: ScaledClock, bind_port: int,
                 send_port: int, host: str = "127.0.0.1") -> None:
        self.v, self.clock = vehicle, clock
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((host, bind_port))
        self.sock.settimeout(0.002)
        self._stamped = False
        if _SO_TIMESTAMPNS is not None:
            try:
                self.sock.setsockopt(socket.SOL_SOCKET, _SO_TIMESTAMPNS, 1)
                self._stamped = True
            except OSError:
                pass
        self.dest = (host, send_port)
        self._t0_ns = clock.now_ns()
        self._stop = threading.Event()
        self._err_logged = -math.inf
        self.lock = threading.Lock()

    def sim_s(self) -> float:
        return (self.clock.now_ns() - self._t0_ns) / 1e9

    def recv(self) -> tuple[bytes, float | None]:
        """One datagram and its arrival in sim s (None if the kernel gave no timestamp)."""
        if not self._stamped:
            return self.sock.recvfrom(65535)[0], None
        data, anc, _flags, _addr = self.sock.recvmsg(65535, socket.CMSG_SPACE(_TS.size))
        for level, typ, cd in anc:
            if level == socket.SOL_SOCKET and typ == _SO_TIMESTAMPNS and len(cd) >= _TS.size:
                sec, nsec = _TS.unpack_from(cd)
                return data, (self.clock.scale_wall_ns(sec * 1_000_000_000 + nsec)
                              - self._t0_ns) / 1e9
        return data, None

    def run(self, duration_s: float | None = None) -> None:
        while not self._stop.is_set():
            arrived = None
            try:
                data, arrived = self.recv()
            except (TimeoutError, BlockingIOError):
                data = None
            except OSError:
                break
            now = self.sim_s()
            with self.lock:
                try:
                    if data:
                        at = now if arrived is None else min(now, max(arrived, self.v.t))
                        self.v.feed(data, at)
                    self.v.advance(now)
                except Exception:  # never let one bad packet freeze the vehicle
                    if now - self._err_logged >= 5.0:  # first, then at most every 5 s
                        self._err_logged = now
                        log.exception("UdpMock: vehicle step failed")
                out = self.v.drain()
            for b in out:
                try:
                    self.sock.sendto(b, self.dest)
                except OSError:
                    pass
            if duration_s is not None and now >= duration_s:
                break

    def start(self) -> threading.Thread:
        th = threading.Thread(target=self.run, daemon=True)
        th.start()
        return th

    def stop(self) -> None:
        self._stop.set()
        self.sock.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="edith sim mock", description=__doc__)
    ap.add_argument("--instance", type=int, default=0)
    ap.add_argument("--profile", default="quad_sim")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--spawn", type=float, nargs=2, default=(0.0, 0.0), metavar=("E", "N"))
    ap.add_argument("--origin", type=float, nargs=4, default=None,
                    metavar=("LAT", "LON", "ALT_MSL", "GEOID_N"),
                    help="scenario origin (default: the vignette origin)")
    ap.add_argument("--bind-port", type=int)
    ap.add_argument("--send-port", type=int)
    ap.add_argument("--duration", type=float)
    a = ap.parse_args(argv)
    origin = Origin(*a.origin) if a.origin else SCENARIO_ORIGIN
    v = MockVehicle(load_profile(a.profile), a.instance, origin, tuple(a.spawn), a.seed)
    m = UdpMock(v, ScaledClock.from_env(), a.bind_port or port("vehicle", a.instance),
                a.send_port or port("shaper_from_vehicle", a.instance))
    try:
        m.run(a.duration)
    except KeyboardInterrupt:
        pass
    return 0
