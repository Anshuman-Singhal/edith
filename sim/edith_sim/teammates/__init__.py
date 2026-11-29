"""Teammate CoT publisher (WS-F; sim spec §3, C98, C55).

Each scenario teammate (`teammates[]`: a scenario `Person` — `{callsign, uid?, path: [{t, e, n}],
sprite?}`, ENU m from `origin`, `t` in sim s since scenario start) is sent as PLI every 2 s,
stale 120 s, type `a-f-G-U-C`, `how=m-s`, remarks starting `EXERCISE`, to the fake CoT router's
UDP port (18088 + EDITH_PORT_BASE). The uid is `Person.uid` when set, else `EDITH-SIM-tm-<n>`
with `n` from a `… 1-<n>` callsign or the list position + 2; duplicate uids are rejected.
Positions come from `mover.interp_path`, the same function `simd` draws teammates with.

    sim = TeammateSim(scenario_dict, clock, t0_ms=clock.now_ms())
    await sim.run()          # or sim.events(now_ms) for the CoT events at an instant
"""

from __future__ import annotations

import asyncio
import re

from edith_common.clock import ScaledClock
from edith_common.geo import Origin, enu_to_lla, hae_m
from edith_common.ports import port
from edith_companion.tak.cot import CotEvent, teammate_uid, to_xml
from edith_companion.tak.events import build_teammate

from edith_sim.mover import interp_path, path_speed
from edith_sim.scenario.model import Person

__all__ = ["Teammate", "TeammateSim", "PLI_S"]

PLI_S = 2.0


class Teammate:
    def __init__(self, person: Person | dict, idx: int):
        self.p = p = person if isinstance(person, Person) else Person.model_validate(person)
        self.callsign = p.callsign
        m = re.fullmatch(r".*\b1-(\d+)", p.callsign)
        self.n = int(m.group(1)) if m else idx
        self.uid = p.uid or teammate_uid(self.n)
        self.team, self.role = "Cyan", "Team Member"

    def state(self, t_s: float) -> tuple[float, float, float, float]:
        """(e, n, course_deg, speed_mps) at scenario time `t_s`."""
        e, n, h = interp_path(self.p.path, t_s)
        return e, n, h, path_speed(self.p.path, t_s)


class TeammateSim:
    def __init__(self, scenario: dict, clock: ScaledClock | None = None, *,
                 t0_ms: int | None = None, host: str = "127.0.0.1", base: int | None = None):
        o = scenario.get("origin") or {}
        self.origin = Origin(o.get("lat", 40.07), o.get("lon", -88.63),
                             o.get("alt_msl", o.get("alt_msl_m", 210.0)), o.get("geoid_n_m", -33.0))
        self.clock = clock or ScaledClock.from_env()
        self.t0_ms = self.clock.now_ms() if t0_ms is None else t0_ms
        self.teammates = [Teammate(s, i + 2) for i, s in enumerate(scenario.get("teammates") or [])]
        uids = [tm.uid for tm in self.teammates]
        if len(set(uids)) != len(uids):
            raise ValueError(f"teammate uids collide: {uids}")
        self.dest = (host, port("cot_router_udp", base=base))
        self.sent = 0
        self._tr: asyncio.DatagramTransport | None = None

    def events(self, now_ms: int) -> list[CotEvent]:
        t_s = (now_ms - self.t0_ms) / 1000.0
        out = []
        for tm in self.teammates:
            e, n, course, speed = tm.state(t_s)
            lat, lon, alt = enu_to_lla(e, n, 0.0, self.origin)
            out.append(build_teammate(tm.n, now_ms, lat, lon, hae_m(alt, self.origin),
                                      callsign=tm.callsign, team=tm.team, role=tm.role,
                                      course=course, speed=speed).with_(uid=tm.uid))
        return out

    def send_once(self) -> None:
        for ev in self.events(self.clock.now_ms()):
            self._tr.sendto(to_xml(ev).encode(), self.dest)
            self.sent += 1

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self._tr, _ = await loop.create_datagram_endpoint(asyncio.DatagramProtocol,
                                                          local_addr=("127.0.0.1", 0))

    async def run(self, duration_s: float | None = None) -> None:
        if self._tr is None:
            await self.start()
        end = None if duration_s is None else self.clock.now_ms() + duration_s * 1000
        while end is None or self.clock.now_ms() < end:
            self.send_once()
            await self.clock.asleep(PLI_S)

    def close(self) -> None:
        if self._tr:
            self._tr.close()
