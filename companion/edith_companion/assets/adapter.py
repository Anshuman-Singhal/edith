"""pymavlink `AssetAdapter` (interfaces §6, C09, C50, C62, C89, C90).

One adapter per vehicle. It `udpin`s on `companion_mavlink` + i (sysid 245), answers the
vehicle's sender address, runs a 1 Hz GCS heartbeat (ScaledClock seconds, so the vehicle's
`COM_DL_LOSS_T` sees sim time) and a link monitor, and turns telemetry into `AssetState`.

Primitives: `arm()`, `takeoff(alt_agl_m)`, `goto(lat, lon, alt_agl_m)`,
`orbit(lat, lon, radius_m, alt_agl_m, vel_mps=5)`, `search(polygon, alt_agl_m, overlap=0.3)`,
`follow(...)` (P2, not implemented), `hold()`, `rtl()`, `land()`, `configure(fence, gf_params)`.
There is no generic `send_command`. Every outbound message passes `OutboundGate.check`; MOTION
primitives take a `proposal_id`, and the gate asks its `authorizer` (the safety core's
`authorize_motion`, the one MOTION authority) before each send.

`execute(proposal_id, steps)` runs a proposal's steps with the C09 composition for a landed
asset and yields one `Execution` per step (plus the `arm` step), each published on
`asset.execution`. `start(proposal_id, steps)` runs it as a cancellable task; `hold(stop_id=)`
cancels every running task and retry first (I7) and then sends the SAFE hold.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import logging
import math
import uuid
from collections.abc import Callable, Sequence
from typing import Any

from edith_common.clock import ScaledClock
from edith_common.geo import SCENARIO_ORIGIN, Origin, enu_to_lla, lla_to_enu, range_m
from edith_common.models import AssetState, Execution
from pymavlink.dialects.v20 import common as mavlink

from edith_companion.assets.link import LOST, OK, LinkMonitor
from edith_companion.assets.outbound import OutboundGate
from edith_companion.assets.px4 import E, M, plan_search
from edith_companion.bus import supervised

__all__ = ["AssetAdapter", "CommandFailed", "ConfigureAborted", "UdpIn"]

log = logging.getLogger("edith.assets")

ACK_TIMEOUT_S = 1.5  # sim s per attempt
ATTEMPTS = 3
LANDED_ON_GROUND = 1
GF_KEYS_PREFIX = "GF_"
DLL_ACTION_NAME = {0: "none", 1: "hold", 2: "return", 3: "land"}


class CommandFailed(RuntimeError):
    pass


class ConfigureAborted(RuntimeError):
    """Fence / GF_* read-back mismatch (or refusal): the configuration is not trusted."""


class UdpIn(asyncio.DatagramProtocol):
    """MAVLink `udpin`: bind, learn the peer from the first datagram, reply to it."""

    def __init__(self, on_bytes: Callable[[bytes], None]) -> None:
        self.on_bytes = on_bytes
        self.transport: asyncio.DatagramTransport | None = None
        self.peer: tuple | None = None

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        self.peer = addr
        self.on_bytes(data)

    def send(self, data: bytes) -> bool:
        if self.transport is None or self.peer is None:
            return False
        self.transport.sendto(data, self.peer)
        return True

    def close(self) -> None:
        if self.transport is not None:
            self.transport.close()


class _Sink:
    def write(self, b: bytes) -> None:  # pymavlink wants a file; we send explicitly
        pass


class AssetAdapter:
    def __init__(self, asset, *, clock: ScaledClock | None = None, bus: Any = None,
                 origin: Origin = SCENARIO_ORIGIN, dl_loss_t: float = 20.0,
                 fail_act_t: float = 5.0, nav_dll_act: int = 2, degraded_after_s: float = 1.5,
                 heartbeat_hz: float = 1.0, orbit_vel_mps: float = 5.0,
                 hfov_deg: float = 70.0, cam_pitch_deg: float = -60.0) -> None:
        self.cfg = asset
        self.asset_id = asset.asset_id
        self.clock = clock or ScaledClock.from_env()
        self.bus = bus
        self.origin = origin
        self.mav = mavlink.MAVLink(_Sink(), srcSystem=M.COMPANION_SYSID,
                                   srcComponent=M.COMPANION_COMPID)
        self._rx = mavlink.MAVLink(None)
        self._rx.robust_parsing = True
        self.gate = OutboundGate(self.asset_id, bus=bus)
        self.link = LinkMonitor(dl_loss_t, fail_act_t, degraded_after_s)
        self.nav_dll_act = nav_dll_act
        self.heartbeat_hz = heartbeat_hz
        self.orbit_vel = orbit_vel_mps
        self.hfov, self.cam_pitch = hfov_deg, cam_pitch_deg
        self.proto: UdpIn | None = None
        self.tsys: int | None = None
        self._waiters: list[tuple[Callable[[Any], bool], asyncio.Future]] = []
        self._bg: list[asyncio.Task] = []
        self.tasks: dict[str, asyncio.Task] = {}
        # (t_s, class, msg) of the last allowed non-heartbeat sends, for tests/witness (bounded)
        self.sent: collections.deque[tuple[float, str, Any]] = collections.deque(maxlen=2000)
        self.executions: list[Execution] = []
        self.configured = False
        # telemetry
        self.mode = 0
        self.armed: bool | None = None
        self.landed: bool | None = None
        self.lat = origin.lat
        self.lon = origin.lon
        self.alt_msl = origin.alt_msl_m
        self.alt_rel = 0.0
        self.vel = (0.0, 0.0, 0.0)
        self.att = (0.0, 0.0, 0.0)
        self.battery = 100.0
        self.last_reached = -1
        self.has_fix = False
        self.home: tuple[float, float] | None = None   # HOME_POSITION, else 1st fix on ground
        self.task_info: dict[str, Any] = {}
        self._heard_hb = asyncio.Event()

    # ------------------------------------------------------------------ lifecycle
    def now_s(self) -> float:
        return self.clock.now_ns() / 1e9

    async def connect(self, timeout_s: float | None = 10.0) -> None:
        loop = asyncio.get_running_loop()
        _, self.proto = await loop.create_datagram_endpoint(
            lambda: UdpIn(self._on_bytes), local_addr=(self.cfg.host, self.cfg.udpin_port()))
        for name, fn in ((f"{self.asset_id}.hb", self._heartbeat_loop),
                         (f"{self.asset_id}.link", self._link_loop)):   # RUN-1: restart on error
            self._bg.append(asyncio.create_task(supervised(name, fn, bus=self.bus), name=name))
        if timeout_s:
            await asyncio.wait_for(self._heard_hb.wait(), timeout_s)  # wall seconds

    async def close(self) -> None:
        self.cancel_tasks()
        for t in self._bg:
            t.cancel()
        for t in self._bg:
            with contextlib.suppress(asyncio.CancelledError):
                await t
        if self.proto:
            self.proto.close()

    async def _heartbeat_loop(self) -> None:
        while True:
            self._send(E.gcs_heartbeat(self.mav))
            await self.clock.asleep(1.0 / self.heartbeat_hz)

    async def _link_loop(self) -> None:
        last_cd: int | None = None
        while True:
            t = self.now_s()
            ch = self.link.update(t)
            if ch:
                prev, new = ch
                self.gate.link_state = new
                log.info("%s link %s -> %s", self.asset_id, prev, new)
                self._pub("asset.link", {"asset_id": self.asset_id, "state": new,
                                         "prev": prev, "t_ms": self.clock.now_ms()})
                self._pub_state()
            cd = self.link.dll_countdown_s(t)
            # Nothing arrives during a jam, so nothing else republishes the state: tick the
            # DLL countdown once per whole sim second (dry run F1; panel and HUD read it).
            if cd is not None and self.armed and self.in_air() and int(cd) != last_cd:
                if last_cd is not None:
                    self._pub_state()
                last_cd = int(cd)
            elif cd is None:
                last_cd = None
            await self.clock.asleep(min(0.1, self.link.next_transition_s(t)))

    # ------------------------------------------------------------------ io
    def _pub(self, topic: str, msg: Any) -> None:
        if self.bus is not None:
            self.bus.publish(topic, msg)

    def _send(self, msg, proposal_id: str | None = None) -> bool:
        d = self.gate.check(msg, proposal_id)
        if not d.allowed:
            return False
        if self.proto is None or not self.proto.send(msg.pack(self.mav)):
            return False
        if msg.get_type() == "HEARTBEAT":
            return True
        self.sent.append((self.now_s(), d.cls, msg))
        if self.bus is not None:
            self.bus.publish("outbound.sent", {
                "asset_id": self.asset_id, "cls": d.cls, "proposal_id": proposal_id,
                "msg": msg.get_type(), "command": getattr(msg, "command", None)})
        return True

    def _on_bytes(self, data: bytes) -> None:
        t = self.now_s()
        for msg in self._rx.parse_buffer(data) or []:
            if msg.get_type() == "BAD_DATA":
                continue
            self.link.on_message(t)  # liveness on any message
            self._handle(msg)
            for pred, fut in list(self._waiters):
                if not fut.done() and pred(msg):
                    fut.set_result(msg)

    async def _wait(self, pred: Callable[[Any], bool], timeout_sim_s: float):
        fut = asyncio.get_running_loop().create_future()
        entry = (pred, fut)
        self._waiters.append(entry)
        try:
            return await asyncio.wait_for(fut, self.clock.sim_to_wall_s(timeout_sim_s))
        finally:
            self._waiters.remove(entry)

    async def until(self, cond: Callable[[], bool], timeout_sim_s: float,
                    poll_sim_s: float = 0.1) -> bool:
        """Poll a telemetry condition (sim seconds)."""
        deadline = self.now_s() + timeout_sim_s
        while not cond():
            if self.now_s() >= deadline:
                return False
            await self.clock.asleep(poll_sim_s)
        return True

    def _handle(self, m) -> None:
        t = m.get_type()
        if m.get_srcSystem() == M.COMPANION_SYSID:
            return
        if t == "HEARTBEAT":
            if m.type == M.TYPE_GCS:
                return
            self.tsys = m.get_srcSystem()
            prev = (self.mode, self.armed)
            self.mode = m.custom_mode
            self.armed = bool(m.base_mode & M.BASE_SAFETY_ARMED)
            self.gate.armed = self.armed
            self._heard_hb.set()
            self._maybe_home()
            if prev != (self.mode, self.armed):
                self._pub("asset.mode", {"asset_id": self.asset_id, "mode": self.mode_name,
                                         "armed": self.armed})
            self._pub_state()
        elif t == "GLOBAL_POSITION_INT":
            self.has_fix = True
            self.lat, self.lon = m.lat / 1e7, m.lon / 1e7
            self._maybe_home()
            self.alt_msl, self.alt_rel = m.alt / 1000.0, m.relative_alt / 1000.0
            self.vel = (m.vx / 100.0, m.vy / 100.0, m.vz / 100.0)
            self._pub_state()
        elif t == "HOME_POSITION":
            self.home = (m.latitude / 1e7, m.longitude / 1e7)
        elif t == "ATTITUDE":
            self.att = tuple(math.degrees(x) for x in (m.roll, m.pitch, m.yaw))
        elif t == "SYS_STATUS":
            if m.battery_remaining >= 0:
                self.battery = float(m.battery_remaining)
        elif t == "EXTENDED_SYS_STATE":
            self.landed = m.landed_state == LANDED_ON_GROUND
        elif t == "MISSION_ITEM_REACHED":
            self.last_reached = m.seq

    # ------------------------------------------------------------------ state
    @property
    def mode_name(self) -> str:
        return M.mode_name(self.mode) if self.mode else "UNKNOWN"

    @property
    def ground_msl(self) -> float:
        return self.alt_msl - self.alt_rel

    def in_air(self) -> bool:
        return self.landed is False

    def telemetry(self) -> AssetState:
        t = self.now_s()
        lst = self.link.state(t)
        last_ms = int((self.link.last_heard_s or 0) * 1000) or self.clock.now_ms()
        fs: dict[str, Any] = {"dll_action": DLL_ACTION_NAME.get(self.nav_dll_act, "none")}
        cd = self.link.dll_countdown_s(t)
        if cd is not None and self.armed and self.in_air():
            fs["dll_countdown_s"] = round(cd, 1)
        task = {k: v for k, v in self.task_info.items() if v is not None}
        return AssetState.model_validate({
            "asset_id": self.asset_id, "callsign": self.cfg.callsign, "chip": self.cfg.chip,
            "kind": self.cfg.kind, "link": {"state": lst, "last_heard_ms": last_ms},
            "pos": {"lat": self.lat, "lon": self.lon, "alt_msl_m": self.alt_msl,
                    "alt_agl_m": self.alt_rel},
            "att": dict(zip(("roll_deg", "pitch_deg", "yaw_deg"), self.att, strict=True)),
            "vel_ned": dict(zip(("n_mps", "e_mps", "d_mps"), self.vel, strict=True)),
            "battery_pct": max(0.0, min(100.0, self.battery)), "mode": self.mode_name,
            "armed": bool(self.armed), "landed": self.landed is not False,
            "failsafe": fs, "task": task, "sensors": [],
        })

    def _maybe_home(self) -> None:
        """Home without HOME_POSITION: the first fix while on the ground (landed, or disarmed:
        PX4 disarms only on the ground), never a mid-flight fix (SAF-13)."""
        if self.home is None and self.has_fix and (self.landed is True or self.armed is False):
            self.home = (self.lat, self.lon)

    def _pub_state(self) -> None:
        # No AssetState before a heartbeat and a position fix: a placeholder position would put
        # the drone at the scenario origin on the HUD and in the world (review SAF-13).
        if self.bus is not None and self.has_fix and self.tsys is not None:
            self.bus.publish("asset.state", self.telemetry())

    # ------------------------------------------------------------------ tasks
    def cancel_tasks(self) -> list[str]:
        """Cancel running tasks, follow loops and retries (I7). -> cancelled task ids."""
        out = []
        for tid, task in list(self.tasks.items()):
            if not task.done():
                task.cancel()
                out.append(tid)
        self.tasks.clear()
        return out

    # ------------------------------------------------------------------ commands
    async def _command(self, msg_fn: Callable[[], Any], command: int,
                       proposal_id: str | None) -> int:
        """Send (with retries) and await COMMAND_ACK. -> MAV_RESULT."""
        if self.tsys is None:
            raise CommandFailed("no vehicle heartbeat yet")
        for _ in range(ATTEMPTS):
            if not self._send(msg_fn(), proposal_id):
                raise CommandFailed(f"outbound gate blocked command {command}")
            try:
                ack = await self._wait(lambda m: m.get_type() == "COMMAND_ACK"
                                       and m.command == command, ACK_TIMEOUT_S)
                return int(ack.result)
            except TimeoutError:
                continue
        raise CommandFailed(f"no COMMAND_ACK for {command}")

    async def _cmd_ok(self, msg_fn, command: int, proposal_id: str | None) -> int:
        r = await self._command(msg_fn, command, proposal_id)
        if r != E.RESULT_ACCEPTED:
            raise CommandFailed(f"command {command} rejected: MAV_RESULT {r}")
        return r

    def _msl(self, alt_agl_m: float) -> float:
        return self.ground_msl + float(alt_agl_m)

    async def arm(self, proposal_id: str | None = None) -> int:
        return await self._cmd_ok(lambda: E.arm(self.mav, self.tsys), E.CMD_COMPONENT_ARM_DISARM,
                                  proposal_id)

    async def takeoff(self, alt_agl_m: float, proposal_id: str | None = None) -> int:
        alt = self._msl(alt_agl_m)
        return await self._cmd_ok(lambda: E.takeoff(self.mav, self.tsys, alt),
                                  E.CMD_NAV_TAKEOFF, proposal_id)

    async def goto(self, lat: float, lon: float, alt_agl_m: float,
                   proposal_id: str | None = None) -> int:
        alt = self._msl(alt_agl_m)
        return await self._cmd_ok(lambda: E.reposition(self.mav, self.tsys, lat, lon, alt),
                                  E.CMD_DO_REPOSITION, proposal_id)

    async def orbit(self, lat: float, lon: float, radius_m: float, alt_agl_m: float,
                    vel_mps: float | None = None, proposal_id: str | None = None) -> int:
        alt, vel = self._msl(alt_agl_m), vel_mps or self.orbit_vel
        return await self._cmd_ok(
            lambda: E.orbit(self.mav, self.tsys, lat, lon, alt, radius_m, vel),
            E.CMD_DO_ORBIT, proposal_id)

    async def rtl(self, proposal_id: str | None = None) -> int:
        return await self._cmd_ok(lambda: E.rtl(self.mav, self.tsys),
                                  E.CMD_NAV_RETURN_TO_LAUNCH, proposal_id)

    async def land(self, proposal_id: str | None = None) -> int:
        return await self._cmd_ok(lambda: E.land(self.mav, self.tsys), E.CMD_NAV_LAND,
                                  proposal_id)

    async def follow(self, uid_stream, standoff_m: float, proposal_id: str | None = None):
        raise NotImplementedError("follow is P2 (D21)")

    async def hold(self, stop_id: str | None = None, ts_ms: int | None = None) -> int | None:
        """Safety-stop hold (SAFE). Cancels tasks and retries first (I7); never queued for a
        lost link (returns None and sends nothing)."""
        self.cancel_tasks()
        if self.link.state(self.now_s()) == LOST:
            return None
        return await self._command(lambda: E.hold(self.mav, self.tsys), E.CMD_DO_SET_MODE, None)

    def search_waypoints(self, polygon: Sequence[tuple[float, float]], alt_agl_m: float,
                         overlap: float = 0.3) -> list[tuple[float, float, float]]:
        """Lat/lon polygon -> shared `plan_search` lawnmower -> (lat, lon, alt_rel) list."""
        enu = [lla_to_enu(lat, lon, self.origin.alt_msl_m, self.origin)[:2]
               for lat, lon in polygon]
        wps = plan_search(enu, alt_agl_m, overlap=overlap, hfov_deg=self.hfov,
                          pitch_deg=self.cam_pitch)
        return [(*enu_to_lla(e, n, 0.0, self.origin)[:2], a) for e, n, a in wps]

    async def upload(self, items: list, mission_type: int, proposal_id: str | None) -> None:
        """MISSION_COUNT / MISSION_REQUEST_INT / MISSION_ITEM_INT / MISSION_ACK handshake."""
        def is_ours(m) -> bool:
            return (m.get_type() in ("MISSION_REQUEST_INT", "MISSION_REQUEST", "MISSION_ACK")
                    and getattr(m, "mission_type", 0) == mission_type)

        for _ in range(ATTEMPTS):
            if not self._send(E.mission_count(self.mav, self.tsys, len(items), mission_type),
                              proposal_id):
                raise CommandFailed("outbound gate blocked MISSION_COUNT")
            while True:
                try:
                    m = await self._wait(is_ours, ACK_TIMEOUT_S * 2)
                except TimeoutError:
                    break  # restart the handshake
                if m.get_type() == "MISSION_ACK":
                    if m.type != E.MISSION_ACCEPTED:
                        raise CommandFailed(f"mission upload rejected: {m.type}")
                    return
                if 0 <= m.seq < len(items):
                    if not self._send(items[m.seq].to_msg(self.mav, self.tsys), proposal_id):
                        raise CommandFailed("outbound gate blocked MISSION_ITEM_INT")
        raise CommandFailed("mission upload timed out")

    async def search(self, polygon: Sequence[tuple[float, float]], alt_agl_m: float,
                     overlap: float = 0.3, proposal_id: str | None = None,
                     start: bool = True) -> int:
        """Upload `[NAV_TAKEOFF if landed, waypoints…]`, then (arm if landed and)
        `MISSION_START`. -> number of mission items."""
        wps = self.search_waypoints(polygon, alt_agl_m, overlap)
        landed = not self.in_air()
        items = E.search_mission(wps, takeoff_alt_rel_m=float(alt_agl_m) if landed else None)
        await self.upload(items, E.MISSION_TYPE_MISSION, proposal_id)
        if start:
            if landed and not self.armed:
                await self.arm(proposal_id)
            await self.mission_start(proposal_id)
        return len(items)

    async def mission_start(self, proposal_id: str | None = None) -> int:
        self.last_reached = -1
        return await self._cmd_ok(lambda: E.mission_start(self.mav, self.tsys),
                                  E.CMD_MISSION_START, proposal_id)

    # ------------------------------------------------------------------ configure (C90)
    async def configure(self, fence: Sequence[tuple[float, float]] | None,
                        gf_params: dict[str, float]) -> None:
        """Disarmed only. Push the inclusion fence and `GF_*` params, read both back; any
        mismatch raises `ConfigureAborted` (the asset is then not configured)."""
        bad = [k for k in gf_params if not k.startswith(GF_KEYS_PREFIX)]
        if bad:
            raise ValueError(f"configure() pushes only GF_* params (C90), not {bad}")
        if self.armed is not False:
            raise ConfigureAborted("configure() needs a disarmed vehicle")
        self.configured = False
        try:
            if fence:
                items = E.fence_items(list(fence))
                await self.upload(items, E.MISSION_TYPE_FENCE, None)
                back = await self._download(E.MISSION_TYPE_FENCE)
                want = [(i.command, i.x, i.y, round(i.p1, 3)) for i in items]
                got = [(i.command, i.x, i.y, round(i.p1, 3)) for i in back]
                if want != got:
                    raise ConfigureAborted(f"fence read-back mismatch: {got} != {want}")
            for name, value in gf_params.items():
                await self._param_set_verified(name, value)
        except CommandFailed as e:
            self._pub("asset.configure", {"asset_id": self.asset_id, "ok": False,
                                          "error": str(e)})
            raise ConfigureAborted(str(e)) from e
        except ConfigureAborted as e:
            self._pub("asset.configure", {"asset_id": self.asset_id, "ok": False,
                                          "error": str(e)})
            raise
        self.configured = True
        self._pub("asset.configure", {"asset_id": self.asset_id, "ok": True,
                                      "fence_vertices": len(fence or []),
                                      "params": dict(gf_params)})

    async def _download(self, mission_type: int) -> list:
        if not self._send(self.mav.mission_request_list_encode(self.tsys, M.VEHICLE_COMPID,
                                                               mission_type)):
            raise CommandFailed("outbound gate blocked MISSION_REQUEST_LIST")
        cnt = await self._wait(lambda m: m.get_type() == "MISSION_COUNT"
                               and getattr(m, "mission_type", 0) == mission_type, ACK_TIMEOUT_S)
        out = []
        for seq in range(cnt.count):
            self._send(self.mav.mission_request_int_encode(self.tsys, M.VEHICLE_COMPID, seq,
                                                           mission_type))
            it = await self._wait(lambda m, s=seq: m.get_type() == "MISSION_ITEM_INT"
                                  and m.seq == s, ACK_TIMEOUT_S)
            out.append(E.MissionItem.from_msg(it))
        self._send(self.mav.mission_ack_encode(self.tsys, M.VEHICLE_COMPID, E.MISSION_ACCEPTED,
                                               mission_type))
        return out

    async def _param_set_verified(self, name: str, value: float) -> None:
        def is_val(m) -> bool:
            pid = m.param_id if isinstance(m.param_id, str) else m.param_id.decode()
            return m.get_type() == "PARAM_VALUE" and pid.rstrip("\x00") == name

        if not self._send(E.param_set(self.mav, self.tsys, name, value)):
            raise CommandFailed(f"outbound gate blocked PARAM_SET {name}")
        await self._wait(is_val, ACK_TIMEOUT_S)
        if not self._send(E.param_request_read(self.mav, self.tsys, name)):
            raise CommandFailed(f"outbound gate blocked PARAM_REQUEST_READ {name}")
        m = await self._wait(is_val, ACK_TIMEOUT_S)
        got = E.decode_param_value(m.param_value, m.param_type)
        if not math.isclose(float(got), float(value), rel_tol=1e-6, abs_tol=1e-6):
            raise ConfigureAborted(f"{name} read back {got}, wanted {value}")

    # ------------------------------------------------------------------ composed tasks (C09)
    def _exec(self, proposal_id: str, step_idx: int, verb: str, status: str, detail: str = "",
              mav_result: int | None = None) -> Execution:
        ex = Execution(exec_id=str(uuid.uuid4()), proposal_id=proposal_id,
                       asset_id=self.asset_id, step_idx=step_idx, verb=verb, status=status,
                       mav_result=mav_result, detail=detail or status,
                       ts_ms=self.clock.now_ms())
        self.executions.append(ex)
        self.task_info.update(proposal_id=proposal_id, step_idx=step_idx, status=status)
        self._pub("asset.execution", ex)
        return ex

    def start(self, proposal_id: str, steps: list[dict], **kw) -> asyncio.Task:
        task = asyncio.create_task(self.execute(proposal_id, steps, **kw),
                                   name=f"{self.asset_id}.{proposal_id}")
        self.tasks[proposal_id] = task
        return task

    async def execute(self, proposal_id: str, steps: list[dict], *,
                      wait_completed: bool = True, timeout_sim_s: float = 600.0) -> list[Execution]:
        """Run `steps` ([{verb, params}], the CommandProposal steps). Params: takeoff
        `alt_agl_m`; goto `lat, lon, alt_agl_m`; orbit/observe `lat, lon, radius_m,
        alt_agl_m`; search `polygon` [[lat, lon]…], `alt_agl_m`, `overlap?`."""
        steps = [s if isinstance(s, dict) else s.model_dump() for s in steps]
        verbs = [s["verb"] for s in steps]
        self.task_info = {"proposal_id": proposal_id, "steps": verbs}
        out: list[Execution] = []
        cur = (0, verbs[0])
        try:
            i = 0
            while i < len(steps):
                verb, p = steps[i]["verb"], steps[i].get("params", {})
                cur = (i, verb)
                if verb == "takeoff" and i + 1 < len(steps) and steps[i + 1]["verb"] == "search":
                    # landed + search: upload [NAV_TAKEOFF, wps] -> arm -> MISSION_START
                    sp = steps[i + 1].get("params", {})
                    alt = float(sp.get("alt_agl_m", p.get("alt_agl_m", 60)))
                    out.append(self._exec(proposal_id, i, "arm", "sent"))
                    n = await self.search(sp["polygon"], alt, sp.get("overlap", 0.3),
                                          proposal_id=proposal_id)
                    out.append(self._exec(proposal_id, i, "arm", "completed"))
                    out.append(self._exec(proposal_id, i, "takeoff", "in_progress",
                                          "mission item 0"))
                    cur = (i + 1, "search")
                    out.append(self._exec(proposal_id, i + 1, "search", "in_progress"))
                    if wait_completed:
                        ok = await self.until(lambda n=n: self.last_reached >= n - 1,
                                              timeout_sim_s)
                        out.append(self._exec(proposal_id, i + 1, "search",
                                              "completed" if ok else "failed"))
                    i += 2
                    continue
                out += await self._step(proposal_id, i, verb, p, wait_completed, timeout_sim_s)
                i += 1
        except asyncio.CancelledError:
            out.append(self._exec(proposal_id, cur[0], cur[1], "aborted", "cancelled by stop"))
            raise
        except CommandFailed as e:
            out.append(self._exec(proposal_id, cur[0], cur[1], "failed", str(e)))
        finally:
            self.tasks.pop(proposal_id, None)
        return out

    async def _ensure_airborne(self, pid: str, i: int, alt: float, out: list) -> None:
        """Landed + goto/orbit/observe: arm -> NAV_TAKEOFF -> wait IN_AIR and ≥0.9×alt."""
        if self.in_air():
            return
        r = await self.arm(pid)
        out.append(self._exec(pid, i, "arm", "completed", mav_result=r))
        r = await self.takeoff(alt, pid)
        out.append(self._exec(pid, i, "takeoff", "accepted", mav_result=r))
        await self.until(lambda: self.in_air() and self.alt_rel >= 0.9 * alt, 120.0)
        out.append(self._exec(pid, i, "takeoff", "completed"))

    async def _step(self, pid: str, i: int, verb: str, p: dict, wait: bool,
                    timeout: float) -> list[Execution]:
        out: list[Execution] = []
        alt = float(p.get("alt_agl_m", 60))
        if verb == "takeoff":
            if not self.armed:
                r = await self.arm(pid)
                out.append(self._exec(pid, i, "arm", "completed", mav_result=r))
            r = await self.takeoff(alt, pid)
            out.append(self._exec(pid, i, verb, "accepted", mav_result=r))
            if wait:
                ok = await self.until(lambda: abs(self.alt_rel - alt) <= 1.5, timeout)
                out.append(self._exec(pid, i, verb, "completed" if ok else "failed"))
        elif verb == "goto":
            await self._ensure_airborne(pid, i, alt, out)
            r = await self.goto(p["lat"], p["lon"], alt, pid)
            out.append(self._exec(pid, i, verb, "accepted", mav_result=r))
            if wait:
                ok = await self.until(lambda: range_m(self.lat, self.lon, p["lat"], p["lon"])
                                      <= 5.0 and self.mode == M.AUTO_LOITER, timeout)
                out.append(self._exec(pid, i, verb, "completed" if ok else "failed"))
        elif verb in ("orbit", "observe"):
            await self._ensure_airborne(pid, i, alt, out)
            r = await self.orbit(p["lat"], p["lon"], float(p.get("radius_m", 50)), alt,
                                 p.get("vel_mps"), pid)
            out.append(self._exec(pid, i, verb, "accepted", mav_result=r))
            await self.until(lambda: self.mode == M.POSCTL_ORBIT, 10.0)
            out.append(self._exec(pid, i, verb, "in_progress", "POSCTL.ORBIT"))
        elif verb == "search":
            n = await self.search(p["polygon"], alt, p.get("overlap", 0.3), proposal_id=pid)
            out.append(self._exec(pid, i, verb, "in_progress"))
            if wait:
                ok = await self.until(lambda: self.last_reached >= n - 1, timeout)
                out.append(self._exec(pid, i, verb, "completed" if ok else "failed"))
        elif verb in ("rtl", "land"):
            fn = self.rtl if verb == "rtl" else self.land
            r = await fn(pid)
            out.append(self._exec(pid, i, verb, "accepted", mav_result=r))
            if wait:
                ok = await self.until(lambda: self.landed is True and not self.armed, timeout)
                out.append(self._exec(pid, i, verb, "completed" if ok else "failed"))
        elif verb == "hold":
            raise CommandFailed("hold is the safety stop, not a proposal step")
        else:
            raise CommandFailed(f"verb {verb!r} not supported by the adapter")
        return out

    @property
    def link_ok(self) -> bool:
        return self.link.state(self.now_s()) == OK
