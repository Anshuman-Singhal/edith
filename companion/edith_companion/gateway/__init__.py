"""Gateway: aiohttp WebSocket :7400 `/v1/ws` and HTTP :7401 (interfaces §3, §5).

WS rules:
- A request with an `Origin` header (a browser) is refused with 403 before the upgrade (L30).
- The first frame must be `sys.hello` with the provisioned `token` (C76, L30); the reply is
  `{role: companion, proto: [1]}` followed at once by a `hud.state` snapshot.
- With `allow_text_injection` (set by the supervisor only with `--headless`, C87) a hello whose
  role is `glasses` or `emulator` is refused (close code 4403).
- Sessions (L33): every authenticated session is a glasses session; the newest one is the active
  one (the safety core owns that, `SafetyCore.active_session`). A new `glasses` or `emulator`
  session closes the older session of the same role (close code 4409 "replaced"): that is the
  same device reconnecting, and its half-open socket must not stay a silent HUD. `fake`
  (scripted and dev clients) sessions are never replaced, so a dev tool next to a run never
  kills the run's FakeGlasses.
- `voice.text` is accepted only with `allow_text_injection` and only inside that session's PTT
  window (`ptt_down`/`bt_ptt_down` .. the matching `ptt_up`/`bt_ptt_up`; temple and BT windows
  are tracked separately, SAF-17); it becomes the session final (`voice.final`, `engine: text`,
  C40). Otherwise it is ignored and logged.
- `sys.ping` 1 Hz both ways; pongs echo `t0_ms` and add `t1_ms`/`t2_ms`. RTT only.
- `hud.state` on change at ≤10 Hz plus a 2 Hz heartbeat (wall clock: glasses rates are wall).
- Binary frames use `edith_common.binframe`; `audio.up` is forwarded only inside a PTT window.
  Downlink `video.*` frames go only to sessions that render video (`glasses`, `emulator`), are
  coalesced to the latest frame per stream and are sent last: control and text frames first
  (FIFO), then the latest `hud.state`, then video (runtime review R2-4), so a slow link drops
  video frames and never freezes the HUD.
- Liveness (review RUN-2, SAF-4): every session has its own writer task and a bounded send queue
  (`hud.state` is coalesced to the latest one), so one client that stops reading never delays
  another client, the HUD loop or a broadcast. A send that takes longer than
  `SEND_TIMEOUT_S` or a full queue closes that session (`gateway.slow_client`). A WebSocket
  heartbeat (`HEARTBEAT_S` = 2 s: a protocol PING after 2 s with nothing received, closed when
  no PONG comes within 1 s) reaps a peer that vanished without a FIN, so `session.closed` (I4)
  fires within ~3 s.

Every accepted inbound message is published on the bus as `glasses.<type>` with a dict
`{session_id, role, type, src, seq, ts_ms, t_recv_ms, rtt_ms, body}` (`body` = typed model).

HTTP: `/healthz` (JSON), `/metrics` (Prometheus text). The companion endpoints `/ui/*` (L30):
loopback peers only (403), `Authorization: Bearer <token>` (401), POST bodies
`Content-Type: application/json` only (415):
- `POST /ui/touch/down {proposal_id}` / `POST /ui/touch/up {proposal_id}`: companion touch
  confirm (`touch_companion`, voice §5). The companion stamps both ends on its own clock
  (SAF-10); an `up` without a matching `down` or a hold over 10 s is refused. The `up` reply
  carries the core's verdict: `{ok: true|false, proposal_id, held_ms, reason}`. Bus `ui.touch
  {proposal_id, down_ms, up_ms}`; the handler writes `result`/`reason` into it, and the gateway
  then publishes `ui.touch.result` with the verdict (logged after it, R2-5). `ui.say` and
  `ui.stop` follow the same request → `.result` pattern.
- `POST /ui/stop {}`: HOLD ALL (`ui.stop`), always available in every mode (C08, C33, SAF-11);
  `./edith stop` calls it. Reply `{ok: true, stop: SafetyStop}`, or HTTP 500 when no stop was
  issued (the core raised, or there is no safety core).
- `GET /ui/hud`: the current `hud.state` body.
- `POST /ui/say {text}`: the presenter panel (`./edith up --demo --glasses` only, env
  `EDITH_LOCAL_SAY=1`, never over the WS): bus `ui.say`, a typed press against the active
  glasses session. Reply `{ok: true, text, result}`; a typed `confirm` is refused with HTTP 409
  `{ok: false, error: "typed_confirm_refused", hint}` (L29), an unparsed line with 422, a core
  error with 500 (R2-5).
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
import os
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from aiohttp import WSMsgType, web
from edith_common import binframe, envelope
from edith_common.clock import ScaledClock
from edith_common.models import SysHello, SysPing, SysPong

from edith_companion.bus import Bus, supervised
from edith_companion.world import HudProjectorPort, MinimalHudProjector, World

from . import auth

__all__ = ["Gateway", "Session", "CLOSE_AUTH", "CLOSE_REFUSED_ROLE", "CLOSE_PROTO", "CLOSE_SLOW",
           "CLOSE_REPLACED",
           "HEARTBEAT_S", "SEND_TIMEOUT_S", "SEND_QUEUE_MAX", "TOUCH_MAX_MS"]

log = logging.getLogger("edith.gateway")

CLOSE_PROTO = 4400
CLOSE_AUTH = 4401
CLOSE_REFUSED_ROLE = 4403
CLOSE_SLOW = 4408
CLOSE_REPLACED = 4409
REPLACED_ROLES = ("glasses", "emulator")   # a reconnect of the same device replaces it (L33)
VIDEO_ROLES = ("glasses", "emulator")      # sessions that draw the inset video
PROTO = [1]
PTT_DOWN = {"ptt_down": "ptt", "bt_ptt_down": "bt_ptt"}
PTT_UP = {"ptt_up": "ptt", "bt_ptt_up": "bt_ptt"}
HEARTBEAT_S = 2.0          # WS PING after 2 s of silence; no PONG within 1 s closes it
SEND_TIMEOUT_S = 2.0       # one frame stuck this long closes the session
SEND_QUEUE_MAX = 256       # queued frames (hud.state is coalesced and never queued)
TOUCH_MAX_MS = 10_000      # longest /ui/touch hold (wall ms)
_sid = itertools.count(1)


@dataclass
class Session:
    session_id: str
    role: str
    ws: web.WebSocketResponse
    hello: SysHello
    request: web.BaseRequest | None = None
    ptt: set[str] = field(default_factory=set)          # open windows: "ptt" / "bt_ptt"
    voice_sessions: set[str] = field(default_factory=set)
    rtt_ms: float | None = None
    last_rx_wall: float = field(default_factory=time.monotonic)
    hud_sent: int = 0
    outq: deque = field(default_factory=deque)           # str | bytes frames, in order
    hud_raw: str | None = None                           # latest hud.state, not yet sent
    video: dict[str, bytes] = field(default_factory=dict)  # latest frame per video stream
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    writer: asyncio.Task | None = None
    dead: bool = False

    @property
    def ptt_open(self) -> bool:
        return bool(self.ptt)


class Gateway:
    def __init__(self, config, bus: Bus, world: World, clock: ScaledClock | None = None,
                 projector: HudProjectorPort | None = None, health: Any = None) -> None:
        self.cfg = config
        # L30, R2-4: never an empty or fixed token. `--token`, else EDITH_TOKEN, else a fresh
        # random one (`token_generated`: the companion prints it; it is in runs/<ts>/token).
        self.token_generated = False
        if not config.token:
            config.token = os.environ.get("EDITH_TOKEN") or ""
        if not config.token:
            config.token, self.token_generated = auth.new_token(), True
        self.bus = bus
        self.world = world
        self.clock = clock or ScaledClock.from_env()
        self.projector = projector or MinimalHudProjector()
        self.health_extra = health  # optional callable -> dict merged into /healthz
        self.src = config.companion_id
        self.sessions: dict[str, Session] = {}
        self._runners: list[web.AppRunner] = []
        self._tasks: list[asyncio.Task] = []
        self._closing: set[asyncio.Task] = set()
        self._dirty = asyncio.Event()
        self._hud_seq = itertools.count()
        self._last_hud_wall = 0.0
        self._touch: tuple[str, int, float] | None = None   # (proposal_id, down_ms, wall s)
        self.heartbeat_s = HEARTBEAT_S
        self.send_timeout_s = SEND_TIMEOUT_S
        self.send_queue_max = SEND_QUEUE_MAX
        self.ws_port: int | None = None
        self.http_port: int | None = None
        self.token_path = None
        self.stats = {"hud_sent": 0, "rx": 0, "rejected_hello": 0, "voice_text_ignored": 0,
                      "slow_closed": 0}
        bus.subscribe("hud.dirty", lambda _t, _m: self._dirty.set())

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        ws_app = web.Application()
        ws_app.router.add_get("/v1/ws", self._ws_handler)
        http_app = web.Application()
        http_app.router.add_get("/healthz", self._healthz)
        http_app.router.add_get("/metrics", self._metrics)
        http_app.router.add_post("/ui/touch/down", self._ui_touch_down)
        http_app.router.add_post("/ui/touch/up", self._ui_touch_up)
        http_app.router.add_post("/ui/say", self._ui_say)
        http_app.router.add_post("/ui/stop", self._ui_stop)
        http_app.router.add_get("/ui/hud", self._ui_hud)
        self.token_path = auth.write_token(self.cfg.resolved_run_dir(), self.cfg.token)
        self.ws_port = await self._serve(ws_app, self.cfg.ws())
        self.http_port = await self._serve(http_app, self.cfg.http())
        for name, fn in (("gateway.hud", self._hud_loop), ("gateway.ping", self._ping_loop)):
            self._tasks.append(asyncio.create_task(supervised(name, fn, bus=self.bus),
                                                   name=name))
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
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        for s in list(self.sessions.values()):
            await self._close(s, 1001, "companion stopping")
        for t in list(self._closing):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        for r in self._runners:
            with contextlib.suppress(Exception):
                await r.cleanup()

    @property
    def ws_url(self) -> str:
        return f"ws://{self.cfg.host}:{self.ws_port}/v1/ws"

    # ------------------------------------------------------------------ send (per session)
    def _env(self, type_: str, body) -> str:
        return envelope.make(type_, body, src=self.src, clock=self.clock).model_dump_json()

    def _enqueue(self, s: Session, frame: str | bytes, *, hud: bool = False) -> None:
        """Hand a frame to the session's writer. Never blocks; a full queue closes it."""
        if s.dead or s.ws.closed:
            return
        if hud:
            s.hud_raw = frame
        elif len(s.outq) >= self.send_queue_max:
            self._kill(s, "send queue full")
            return
        else:
            s.outq.append(frame)
        s.wake.set()

    async def _writer(self, s: Session) -> None:
        try:
            while True:
                await s.wake.wait()
                s.wake.clear()
                while not s.dead:
                    hud = False
                    if s.outq:                       # control/text: first, in order
                        frame = s.outq.popleft()
                    elif s.hud_raw is not None:      # then the latest HUD
                        frame, s.hud_raw, hud = s.hud_raw, None, True
                    elif s.video:                    # video last, oldest stream first
                        frame = s.video.pop(next(iter(s.video)))
                    else:
                        break
                    send = s.ws.send_bytes if isinstance(frame, bytes) else s.ws.send_str
                    await asyncio.wait_for(send(frame), self.send_timeout_s)
                    if hud:
                        s.hud_sent += 1
                        self.stats["hud_sent"] += 1
        except TimeoutError:
            self._kill(s, f"send stalled > {self.send_timeout_s:g} s")
        except (ConnectionError, RuntimeError):
            return                                   # closing; the reader ends the session

    def _kill(self, s: Session, why: str) -> None:
        """Drop a slow or dead client at once: the reader ends and `session.closed` fires."""
        if s.dead:
            return
        s.dead = True
        s.outq.clear()
        s.video.clear()
        self.stats["slow_closed"] += 1
        log.warning("closing session %s (%s): %s", s.session_id, s.role, why)
        self.bus.publish("gateway.slow_client", {"session_id": s.session_id, "role": s.role,
                                                 "reason": why})
        tr = s.request.transport if s.request is not None else None
        if tr is not None:
            tr.abort()

    def _replace(self, old: Session, new: Session) -> None:
        """`old` is the same device's previous session (L33): close it (4409). Its inputs keep
        arriving until the close completes; they can only stop (it is not the active one)."""
        old.dead = True
        old.outq.clear()
        log.info("session %s (%s) replaced by %s", old.session_id, old.role, new.session_id)
        self.bus.publish("gateway.replaced", {"session_id": old.session_id, "role": old.role,
                                              "by": new.session_id})
        t = asyncio.get_running_loop().create_task(
            self._close(old, CLOSE_REPLACED, f"replaced by {new.session_id}"))
        self._closing.add(t)
        t.add_done_callback(self._closing.discard)

    async def _close(self, s: Session, code: int, why: str) -> None:
        if s.writer is not None:
            s.writer.cancel()
        try:
            await asyncio.wait_for(s.ws.close(code=code, message=why.encode()[:120]), 1.0)
        except Exception:  # noqa: BLE001 - a dead peer: drop the transport
            tr = s.request.transport if s.request is not None else None
            if tr is not None:
                tr.abort()

    async def _send(self, s: Session, type_: str, body) -> None:
        self._enqueue(s, self._env(type_, body))

    async def send_to(self, session_id: str, type_: str, body) -> None:
        """One message to one session (a no-op once it has gone)."""
        s = self.sessions.get(session_id)
        if s is not None:
            self._enqueue(s, self._env(type_, body))

    async def broadcast(self, type_: str, body) -> None:
        raw = self._env(type_, body)
        for s in list(self.sessions.values()):
            self._enqueue(s, raw)

    async def send_binary(self, header: dict, payload: bytes) -> None:
        frame = binframe.pack(header, payload)
        stream = str(header.get("stream", ""))
        for s in list(self.sessions.values()):
            if not stream.startswith("video."):
                self._enqueue(s, frame)
            elif s.role in VIDEO_ROLES and not (s.dead or s.ws.closed):
                s.video.pop(stream, None)            # coalesce: only the latest frame
                s.video[stream] = frame
                s.wake.set()

    def hud_state(self):
        return self.projector.project(self.world, self.clock.now_ms(), next(self._hud_seq))

    async def push_hud(self) -> None:
        self._last_hud_wall = time.monotonic()
        raw = self._env("hud.state", self.hud_state())
        for s in list(self.sessions.values()):
            self._enqueue(s, raw, hud=True)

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
                await self._send(s, "sys.ping", SysPing(t0_ms=self.clock.now_ms()))

    # ------------------------------------------------------------------ WS
    async def _ws_handler(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Origin") is not None:     # a browser page (L30)
            self.stats["rejected_hello"] += 1
            self.bus.publish("gateway.refused", {"code": 403, "reason": "browser Origin"})
            log.warning("refusing WS upgrade with Origin %r", request.headers.get("Origin"))
            return web.json_response({"ok": False, "error": "browser Origin refused"},
                                     status=403)
        ws = web.WebSocketResponse(heartbeat=self.heartbeat_s, timeout=1.0,
                                   max_msg_size=8 * 1024 * 1024)
        await ws.prepare(request)
        session = await self._handshake(ws)
        if session is None:
            return ws
        session.request = request
        session.writer = asyncio.create_task(self._writer(session),
                                             name=f"gateway.tx.{session.session_id}")
        self.sessions[session.session_id] = session
        if session.role in REPLACED_ROLES:
            for old in [x for x in self.sessions.values()
                        if x is not session and x.role == session.role and not x.dead]:
                self._replace(old, session)
        self.bus.publish("session.open", {"session_id": session.session_id,
                                          "role": session.role})
        try:
            await self._send(session, "sys.hello", SysHello(role="companion", proto=PROTO))
            self._send_snapshot(session)
            async for msg in ws:
                session.last_rx_wall = time.monotonic()
                if msg.type == WSMsgType.TEXT:
                    await self._on_text(session, msg.data)
                elif msg.type == WSMsgType.BINARY:
                    self._on_binary(session, msg.data)
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            session.dead = True
            session.writer.cancel()
            self.sessions.pop(session.session_id, None)
            self.bus.publish("session.closed", {"session_id": session.session_id,
                                                "role": session.role})  # I4
        return ws

    def _send_snapshot(self, s: Session) -> None:
        self._enqueue(s, self._env("hud.state", self.hud_state()), hud=True)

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
        if not auth.token_ok(h.token, self.cfg.token):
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
            k = env.body.kind
            if k in PTT_DOWN:
                s.ptt.add(PTT_DOWN[k])
            elif k in PTT_UP:
                s.ptt.discard(PTT_UP[k])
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
                                                      "role": s.role, "header": hdr,
                                                      "payload": payload})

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

    @staticmethod
    def _no(status: int, error: str) -> web.Response:
        return web.json_response({"ok": False, "error": error}, status=status)

    async def _ui(self, request: web.Request, *, body: bool = True
                  ) -> tuple[dict | None, web.Response | None]:
        """L30 checks for `/ui/*`: loopback peer, Bearer token, JSON body. -> (body, refusal)."""
        if not auth.is_loopback(request):
            return None, self._no(403, "loopback only")
        if not auth.token_ok(auth.bearer(request), self.cfg.token):
            return None, self._no(401, "need Authorization: Bearer <token>")
        if not body:
            return {}, None
        if request.content_type != "application/json":
            return None, self._no(415, "Content-Type must be application/json")
        try:
            b = await request.json() if request.can_read_body else {}
        except ValueError:
            return None, self._no(400, "bad JSON")
        if not isinstance(b, dict):
            return None, self._no(400, "body must be a JSON object")
        return b, None

    async def _ui_touch_down(self, request: web.Request) -> web.Response:
        down = self.clock.now_ms()                       # DOWN on the companion clock
        b, no = await self._ui(request)
        if no is not None:
            return no
        pid = b.get("proposal_id")
        if not isinstance(pid, str) or not pid:
            return self._no(400, "need {proposal_id}")
        self._touch = (pid, down, time.monotonic())
        return web.json_response({"ok": True, "proposal_id": pid, "down_ms": down})

    async def _ui_touch_up(self, request: web.Request) -> web.Response:
        up = self.clock.now_ms()
        b, no = await self._ui(request)
        if no is not None:
            return no
        pid = b.get("proposal_id")
        t, self._touch = self._touch, None
        if t is None or t[0] != pid:
            return self._no(409, "no /ui/touch/down for this card")
        held_wall_ms = (time.monotonic() - t[2]) * 1000
        if held_wall_ms > TOUCH_MAX_MS:
            return self._no(409, f"hold over {TOUCH_MAX_MS // 1000} s")
        rec = self._ask("ui.touch", {"proposal_id": pid, "down_ms": t[1], "up_ms": up},
                        result=None, reason="no safety core")
        return web.json_response({"ok": rec["result"] is True, "proposal_id": pid,
                                  "held_ms": round(held_wall_ms), "reason": rec["reason"]})

    async def _ui_say(self, request: web.Request) -> web.Response:
        b, no = await self._ui(request)
        if no is not None:
            return no
        if os.environ.get("EDITH_LOCAL_SAY") != "1":
            return self._no(404, "panel disabled")
        text = str(b.get("text") or "").strip()
        if not text or len(text) > 300:
            return self._no(400, "need {text}: 1..300 chars")
        rec = self._ask("ui.say", {"text": text, "t_recv_ms": self.clock.now_ms()},
                        result=None, error=None, hint=None)
        if rec["result"] is None and rec["error"] is None:
            rec["error"] = "no safety core"
        if rec["error"] is not None:                     # 409: typed confirm refused (L29)
            status = {"typed_confirm_refused": 409, "unparsed": 422}.get(rec["error"], 500)
            return web.json_response({"ok": False, "text": text, "error": rec["error"],
                                      "hint": rec["hint"]}, status=status)
        return web.json_response({"ok": True, "text": text, "result": rec["result"]})

    async def _ui_stop(self, request: web.Request) -> web.Response:
        _b, no = await self._ui(request)
        if no is not None:
            return no
        rec = self._ask("ui.stop", {"source": "companion"}, result=None)
        if rec["result"] is None:                        # the core raised, or no core
            return web.json_response({"ok": False, "stop": None,
                                      "error": rec.get("error") or "stop not issued"},
                                     status=500)
        return web.json_response({"ok": True, "stop": rec["result"]})

    def _ask(self, topic: str, req: dict, **defaults: Any) -> dict:
        """Publish a `/ui/*` request on the bus; its handler writes the verdict into the
        record. The event log sees the request as sent, then `<topic>.result` with the verdict
        (review R2-5), never a request row with a placeholder verdict."""
        rec = dict(req)
        self.bus.publish(topic, rec)
        for k, v in defaults.items():
            rec.setdefault(k, v)
        self.bus.publish(f"{topic}.result", dict(rec))
        return rec

    async def _ui_hud(self, request: web.Request) -> web.Response:
        _b, no = await self._ui(request, body=False)
        if no is not None:
            return no
        st = self.projector.project(self.world, self.clock.now_ms(), 0)  # glasses seq untouched
        return web.Response(text=st.model_dump_json(), content_type="application/json")

    async def _metrics(self, request: web.Request) -> web.Response:
        lines = [f"edith_gateway_sessions {len(self.sessions)}"]
        lines += [f"edith_gateway_{k} {v}" for k, v in self.stats.items()]
        lines += [f'edith_bus_published_total{{topic="{k}"}} {v}'
                  for k, v in sorted(self.bus.counts.items())]
        return web.Response(text="\n".join(lines) + "\n", content_type="text/plain")
