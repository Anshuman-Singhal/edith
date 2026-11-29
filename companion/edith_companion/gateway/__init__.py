"""Gateway: aiohttp WebSocket :7400 `/v1/ws` and HTTP :7401 (interfaces §3, §5).

WS rules:
- The first frame must be `sys.hello` with the provisioned `token` (C76); the reply is
  `{role: companion, proto: [1]}` followed at once by a `hud.state` snapshot.
- With `allow_text_injection` (set by the supervisor only with `--headless`, C87) a hello whose
  role is `glasses` or `emulator` is refused (close code 4403).
- `voice.text` is accepted only with `allow_text_injection` and only inside that session's PTT
  window (`ptt_down`/`bt_ptt_down` .. `ptt_up`/`bt_ptt_up`); it becomes the session final
  (`voice.final`, `engine: text`, C40). Otherwise it is ignored and logged.
- `sys.ping` 1 Hz both ways; pongs echo `t0_ms` and add `t1_ms`/`t2_ms`. RTT only.
- `hud.state` on change at ≤10 Hz plus a 2 Hz heartbeat (wall clock: glasses rates are wall).
- Binary frames use `edith_common.binframe`; `audio.up` is forwarded only inside a PTT window.

Every accepted inbound message is published on the bus as `glasses.<type>` with a dict
`{session_id, role, type, src, seq, ts_ms, t_recv_ms, rtt_ms, body}` (`body` = typed model).
HTTP: `/healthz` (JSON), `/metrics` (Prometheus text), `POST /ui/touch` (companion touch
confirm: JSON `{token, proposal_id, hold_ms}`; the release is the request's receipt on the
companion clock and the DOWN is `hold_ms` before it; published as `ui.touch
{proposal_id, down_ms, up_ms}` for the safety core's `touch_companion` method, voice §5).
Presenter panel (`./edith up --demo --glasses` only; env `EDITH_LOCAL_SAY=1`, loopback peers
and the token required, never over the WS): `POST /ui/say {token, text}` → bus `ui.say` (a typed
utterance pressed as `trigger: text` against the active glasses session), `POST /ui/stop
{token}` → `ui.stop` (HOLD ALL), `GET /ui/hud?token=` → the current `hud.state` body.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import itertools
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any

from aiohttp import WSMsgType, web
from edith_common import binframe, envelope
from edith_common.clock import ScaledClock
from edith_common.models import SysHello, SysPing, SysPong

from edith_companion.bus import Bus
from edith_companion.world import HudProjectorPort, MinimalHudProjector, World

__all__ = ["Gateway", "Session", "CLOSE_AUTH", "CLOSE_REFUSED_ROLE", "CLOSE_PROTO"]

log = logging.getLogger("edith.gateway")

CLOSE_PROTO = 4400
CLOSE_AUTH = 4401
CLOSE_REFUSED_ROLE = 4403
PROTO = [1]
PTT_DOWN = ("ptt_down", "bt_ptt_down")
PTT_UP = ("ptt_up", "bt_ptt_up")
_sid = itertools.count(1)


@dataclass
class Session:
    session_id: str
    role: str
    ws: web.WebSocketResponse
    hello: SysHello
    ptt_open: bool = False
    voice_sessions: set[str] = field(default_factory=set)
    rtt_ms: float | None = None
    last_rx_wall: float = field(default_factory=time.monotonic)
    hud_sent: int = 0


class Gateway:
    def __init__(self, config, bus: Bus, world: World, clock: ScaledClock | None = None,
                 projector: HudProjectorPort | None = None, health: Any = None) -> None:
        self.cfg = config
        self.bus = bus
        self.world = world
        self.clock = clock or ScaledClock.from_env()
        self.projector = projector or MinimalHudProjector()
        self.health_extra = health  # optional callable -> dict merged into /healthz
        self.src = config.companion_id
        self.sessions: dict[str, Session] = {}
        self._runners: list[web.AppRunner] = []
        self._tasks: list[asyncio.Task] = []
        self._dirty = asyncio.Event()
        self._hud_seq = itertools.count()
        self._last_hud_wall = 0.0
        self.ws_port: int | None = None
        self.http_port: int | None = None
        self.stats = {"hud_sent": 0, "rx": 0, "rejected_hello": 0, "voice_text_ignored": 0}
        bus.subscribe("hud.dirty", lambda _t, _m: self._dirty.set())

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        ws_app = web.Application()
        ws_app.router.add_get("/v1/ws", self._ws_handler)
        http_app = web.Application()
        http_app.router.add_get("/healthz", self._healthz)
        http_app.router.add_get("/metrics", self._metrics)
        http_app.router.add_post("/ui/touch", self._ui_touch)
        http_app.router.add_post("/ui/say", self._ui_say)
        http_app.router.add_post("/ui/stop", self._ui_stop)
        http_app.router.add_get("/ui/hud", self._ui_hud)
        self.ws_port = await self._serve(ws_app, self.cfg.ws())
        self.http_port = await self._serve(http_app, self.cfg.http())
        self._tasks.append(asyncio.create_task(self._hud_loop(), name="gateway.hud"))
        self._tasks.append(asyncio.create_task(self._ping_loop(), name="gateway.ping"))
        log.info("gateway ws :%s http :%s", self.ws_port, self.http_port)

    async def _serve(self, app: web.Application, port: int) -> int:
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, self.cfg.host, port)
        await site.start()
        self._runners.append(runner)
        return site._server.sockets[0].getsockname()[1]  # actual port (0 = ephemeral)

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await t
        for s in list(self.sessions.values()):
            await s.ws.close()
        for r in self._runners:
            await r.cleanup()

    @property
    def ws_url(self) -> str:
        return f"ws://{self.cfg.host}:{self.ws_port}/v1/ws"

    # ------------------------------------------------------------------ send
    def _env(self, type_: str, body) -> str:
        return envelope.make(type_, body, src=self.src, clock=self.clock).model_dump_json()

    async def _send(self, s: Session, type_: str, body) -> None:
        if not s.ws.closed:
            await s.ws.send_str(self._env(type_, body))

    async def broadcast(self, type_: str, body) -> None:
        raw = self._env(type_, body)
        for s in list(self.sessions.values()):
            if not s.ws.closed:
                with contextlib.suppress(ConnectionError, RuntimeError):
                    await s.ws.send_str(raw)

    async def send_binary(self, header: dict, payload: bytes) -> None:
        frame = binframe.pack(header, payload)
        for s in list(self.sessions.values()):
            if not s.ws.closed:
                with contextlib.suppress(ConnectionError, RuntimeError):
                    await s.ws.send_bytes(frame)

    def hud_state(self):
        return self.projector.project(self.world, self.clock.now_ms(), next(self._hud_seq))

    async def push_hud(self) -> None:
        self._last_hud_wall = time.monotonic()
        st = self.hud_state()
        raw = self._env("hud.state", st)
        for s in list(self.sessions.values()):
            if not s.ws.closed:
                with contextlib.suppress(ConnectionError, RuntimeError):
                    await s.ws.send_str(raw)
                    s.hud_sent += 1
                    self.stats["hud_sent"] += 1

    async def _hud_loop(self) -> None:
        min_dt = 1.0 / self.cfg.hud_max_hz
        hb_dt = 1.0 / self.cfg.hud_heartbeat_hz
        while True:
            since = time.monotonic() - self._last_hud_wall
            if self._dirty.is_set() and since >= min_dt:
                self._dirty.clear()
                await self.push_hud()
                continue
            if since >= hb_dt:
                await self.push_hud()
                continue
            if self._dirty.is_set():
                await asyncio.sleep(min_dt - since)
                continue
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._dirty.wait(), timeout=max(0.001, hb_dt - since))

    async def _ping_loop(self) -> None:
        while True:
            await asyncio.sleep(1.0 / self.cfg.ping_hz)
            for s in list(self.sessions.values()):
                with contextlib.suppress(ConnectionError, RuntimeError):
                    await self._send(s, "sys.ping", SysPing(t0_ms=self.clock.now_ms()))

    # ------------------------------------------------------------------ WS
    async def _ws_handler(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=None, max_msg_size=8 * 1024 * 1024)
        await ws.prepare(request)
        session = await self._handshake(ws)
        if session is None:
            return ws
        self.sessions[session.session_id] = session
        self.bus.publish("session.open", {"session_id": session.session_id,
                                          "role": session.role})
        try:
            await self._send(session, "sys.hello", SysHello(role="companion", proto=PROTO))
            await self._send_snapshot(session)
            async for msg in ws:
                session.last_rx_wall = time.monotonic()
                if msg.type == WSMsgType.TEXT:
                    await self._on_text(session, msg.data)
                elif msg.type == WSMsgType.BINARY:
                    self._on_binary(session, msg.data)
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            self.sessions.pop(session.session_id, None)
            self.bus.publish("session.closed", {"session_id": session.session_id,
                                                "role": session.role})  # I4
        return ws

    async def _send_snapshot(self, s: Session) -> None:
        st = self.hud_state()
        await self._send(s, "hud.state", st)
        s.hud_sent += 1
        self.stats["hud_sent"] += 1

    async def _refuse(self, ws, code: int, why: str) -> None:
        self.stats["rejected_hello"] += 1
        self.bus.publish("gateway.refused", {"code": code, "reason": why})
        log.warning("refusing client: %s", why)
        await ws.close(code=code, message=why.encode()[:120])

    async def _handshake(self, ws) -> Session | None:
        try:
            msg = await ws.receive(timeout=5.0)
        except TimeoutError:
            await self._refuse(ws, CLOSE_PROTO, "no sys.hello within 5 s")
            return None
        if msg.type != WSMsgType.TEXT:
            await self._refuse(ws, CLOSE_PROTO, "first frame must be sys.hello")
            return None
        try:
            env = envelope.parse(msg.data)
        except Exception as e:  # noqa: BLE001
            await self._refuse(ws, CLOSE_PROTO, f"bad hello: {type(e).__name__}")
            return None
        if env.type != "sys.hello" or not isinstance(env.body, SysHello):
            await self._refuse(ws, CLOSE_PROTO, "first message must be sys.hello")
            return None
        h: SysHello = env.body
        if h.role == "companion" or 1 not in h.proto:
            await self._refuse(ws, CLOSE_PROTO, f"unsupported role/proto {h.role} {h.proto}")
            return None
        if h.token != self.cfg.token:
            await self._refuse(ws, CLOSE_AUTH, "bad token")
            return None
        if self.cfg.allow_text_injection and h.role in ("glasses", "emulator"):
            await self._refuse(ws, CLOSE_REFUSED_ROLE,
                               f"role {h.role} refused: text injection is enabled (C87)")
            return None
        return Session(f"s{next(_sid)}", h.role, ws, h)

    async def _on_text(self, s: Session, data: str) -> None:
        t_recv = self.clock.now_ms()
        try:
            env = envelope.parse(data)
        except Exception as e:  # noqa: BLE001
            self.bus.publish("gateway.bad_message", {"session_id": s.session_id,
                                                     "error": f"{type(e).__name__}: {e}"[:300]})
            return
        self.stats["rx"] += 1
        t = env.type
        if t == "sys.ping":
            t1 = self.clock.now_ms()
            await self._send(s, "sys.pong", SysPong(t0_ms=env.body.t0_ms, t1_ms=t1,
                                                    t2_ms=self.clock.now_ms()))
            return
        if t == "sys.pong":
            s.rtt_ms = max(0, self.clock.now_ms() - env.body.t0_ms) / self.clock.speed
            self.bus.publish("glasses.rtt", {"session_id": s.session_id, "rtt_ms": s.rtt_ms})
            return
        if t == "sys.hello":
            return
        if t == "input.event":
            if env.body.kind in PTT_DOWN:
                s.ptt_open = True
            elif env.body.kind in PTT_UP:
                s.ptt_open = False
        elif t == "voice.session.start":
            s.voice_sessions.add(env.body.session_id)
        elif t == "voice.session.stop":
            s.voice_sessions.discard(env.body.session_id)
        elif t == "voice.text":
            if not (self.cfg.allow_text_injection and s.ptt_open):
                self.stats["voice_text_ignored"] += 1
                why = "injection disabled" if not self.cfg.allow_text_injection else \
                    "outside PTT window"
                self.bus.publish("gateway.voice_text_ignored",
                                 {"session_id": s.session_id, "reason": why,
                                  "text": env.body.text})
                return
        elif t == "head.pose":
            self.world.set_operator_heading(env.body.heading_deg, env.body.heading_unc_deg)
        rec = {"session_id": s.session_id, "role": s.role, "type": t, "src": env.src,
               "seq": env.seq, "ts_ms": env.ts_ms, "t_recv_ms": t_recv, "rtt_ms": s.rtt_ms,
               "body": env.body}
        self.bus.publish(f"glasses.{t}", rec)
        if t == "voice.text":
            self.bus.publish("voice.final", {"session_id": env.body.session_id,
                                             "text": env.body.text, "conf": None,
                                             "engine": "text", "t_recv_ms": t_recv,
                                             "gw_session": s.session_id})

    def _on_binary(self, s: Session, data: bytes) -> None:
        try:
            hdr, payload = binframe.unpack(data)
        except (ValueError, json.JSONDecodeError, Exception):  # noqa: BLE001
            self.bus.publish("gateway.bad_binary", {"session_id": s.session_id})
            return
        stream = hdr["stream"]
        if stream == "audio.up" and not s.ptt_open:
            return  # audio only inside a PTT window
        self.bus.publish(f"glasses.binary.{stream}", {"session_id": s.session_id,
                                                      "header": hdr, "payload": payload})

    # ------------------------------------------------------------------ HTTP
    async def _healthz(self, request: web.Request) -> web.Response:
        body = {"ok": True, "companion_id": self.src, "ts_ms": self.clock.now_ms(),
                "speed": self.clock.speed,
                "allow_text_injection": self.cfg.allow_text_injection,
                "sessions": [{"id": s.session_id, "role": s.role}
                             for s in self.sessions.values()],
                "assets": {k: v.link.state for k, v in self.world.assets.items()}}
        if self.health_extra:
            body.update(self.health_extra())
        return web.json_response(body)

    async def _ui_touch(self, request: web.Request) -> web.Response:
        up = self.clock.now_ms()
        try:
            b = await request.json()
            pid, hold = str(b["proposal_id"]), float(b["hold_ms"])
        except (ValueError, KeyError, TypeError):
            return web.json_response({"ok": False, "error": "need {token, proposal_id, "
                                      "hold_ms}"}, status=400)
        tok = b.get("token") or request.headers.get("X-Edith-Token")
        if tok != self.cfg.token:
            return web.json_response({"ok": False, "error": "bad token"}, status=401)
        if not 0 <= hold <= 60_000:
            return web.json_response({"ok": False, "error": "hold_ms out of range"}, status=400)
        down = int(up - hold * self.clock.speed)      # hold is wall ms; the core is ScaledClock
        self.bus.publish("ui.touch", {"proposal_id": pid, "down_ms": down, "up_ms": up})
        return web.json_response({"ok": True, "proposal_id": pid, "down_ms": down,
                                  "up_ms": up})

    def _local_panel(self, request: web.Request, token: str | None) -> web.Response | None:
        """None if this request may use the presenter panel, else the refusal."""
        if os.environ.get("EDITH_LOCAL_SAY") != "1":
            return web.json_response({"ok": False, "error": "panel disabled"}, status=404)
        try:
            loop = ipaddress.ip_address((request.remote or "").split("%")[0]).is_loopback
        except ValueError:
            loop = False
        if not loop:
            return web.json_response({"ok": False, "error": "loopback only"}, status=403)
        if token != self.cfg.token:
            return web.json_response({"ok": False, "error": "bad token"}, status=401)
        return None

    async def _ui_say(self, request: web.Request) -> web.Response:
        try:
            b = await request.json()
            text = str(b["text"]).strip()
        except (ValueError, KeyError, TypeError):
            return web.json_response({"ok": False, "error": "need {token, text}"}, status=400)
        if (no := self._local_panel(request, b.get("token"))) is not None:
            return no
        if not text or len(text) > 300:
            return web.json_response({"ok": False, "error": "text 1..300 chars"}, status=400)
        rec = {"text": text, "t_recv_ms": self.clock.now_ms(), "result": None}
        self.bus.publish("ui.say", rec)
        return web.json_response({"ok": True, "text": text, "result": rec["result"]})

    async def _ui_stop(self, request: web.Request) -> web.Response:
        try:
            b = await request.json()
        except ValueError:
            b = {}
        if (no := self._local_panel(request, b.get("token"))) is not None:
            return no
        self.bus.publish("ui.stop", {"source": "companion"})
        return web.json_response({"ok": True})

    async def _ui_hud(self, request: web.Request) -> web.Response:
        if (no := self._local_panel(request, request.query.get("token"))) is not None:
            return no
        st = self.projector.project(self.world, self.clock.now_ms(), 0)  # glasses seq untouched
        return web.Response(text=st.model_dump_json(), content_type="application/json")

    async def _metrics(self, request: web.Request) -> web.Response:
        lines = [f"edith_gateway_sessions {len(self.sessions)}"]
        lines += [f"edith_gateway_{k} {v}" for k, v in self.stats.items()]
        lines += [f'edith_bus_published_total{{topic="{k}"}} {v}'
                  for k, v in sorted(self.bus.counts.items())]
        return web.Response(text="\n".join(lines) + "\n", content_type="text/plain")
