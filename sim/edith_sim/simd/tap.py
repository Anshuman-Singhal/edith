"""True-pose source: the linkshaper's unimpaired MAVLink copy on UDP 14640+i (interfaces §5).

Keeps a short history of (sim time, Pose) from GLOBAL_POSITION_INT + ATTITUDE so the camera can
sample the pose at ``t − skew``.
"""

from __future__ import annotations

import bisect
import math
import socket
from collections.abc import Callable

from edith_common.geo import wrap360
from edith_common.ports import port
from pymavlink.dialects.v20 import common as mavlink

from edith_sim.simd.geometry import Pose, lerp_pose


class PoseHistory:
    def __init__(self, keep_s: float = 5.0):
        self.ts: list[float] = []
        self.poses: list[Pose] = []
        self.keep_s = keep_s

    def add(self, p: Pose) -> None:
        if self.ts and p.t < self.ts[-1]:
            return
        if self.ts and p.t == self.ts[-1]:      # same arrival instant: newest sample wins
            self.poses[-1] = p
            return
        self.ts.append(p.t)
        self.poses.append(p)
        while self.ts and self.ts[0] < p.t - self.keep_s:
            self.ts.pop(0)
            self.poses.pop(0)

    def __bool__(self) -> bool:
        return bool(self.poses)

    def at(self, t: float) -> Pose:
        i = bisect.bisect_left(self.ts, t)
        if i <= 0:
            return self.poses[0]
        if i >= len(self.ts):
            return self.poses[-1]
        return lerp_pose(self.poses[i - 1], self.poses[i], t)


class MavTap:
    """Non-blocking reader of the truth tap; ``poll(t_sim)`` timestamps samples on arrival."""

    def __init__(self, instance: int, host: str = "127.0.0.1", bind: bool = True):
        self.mav = mavlink.MAVLink(None)
        self.mav.robust_parsing = True
        self.hist = PoseHistory()
        self._gpi = None
        self._att = None
        self.sock = None
        if bind:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.sock.bind((host, port("truth_tap", instance)))
            self.sock.setblocking(False)

    def feed(self, data: bytes, t_sim: float) -> None:
        for m in self.mav.parse_buffer(data) or []:
            name = m.get_type()
            if name == "GLOBAL_POSITION_INT":
                self._gpi = m
            elif name == "ATTITUDE":
                self._att = m
            else:
                continue
            if self._gpi is not None:
                g, a = self._gpi, self._att
                yaw = wrap360(math.degrees(a.yaw)) if a is not None else (g.hdg / 100.0 if g.hdg != 65535 else 0.0)
                self.hist.add(Pose(t_sim, g.lat / 1e7, g.lon / 1e7, g.alt / 1000.0,
                                   g.relative_alt / 1000.0,
                                   math.degrees(a.roll) if a is not None else 0.0,
                                   math.degrees(a.pitch) if a is not None else 0.0, yaw))

    def poll(self, t_sim: float, max_packets: int = 256) -> None:
        if self.sock is None:
            return
        for _ in range(max_packets):
            try:
                data = self.sock.recv(65535)
            except (BlockingIOError, InterruptedError):
                return
            self.feed(data, t_sim)

    def pose_at(self) -> Callable[[float], Pose] | None:
        return self.hist.at if self.hist else None

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()
