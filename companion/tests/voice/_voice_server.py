"""Minimal in-test companion WS endpoint (`/v1/ws`) wired to a `VoiceService`, standing in for
the WS-B gateway until it merges. It also shows the wiring WS-B needs (docs/requests/c.md)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from typing import Any

from aiohttp import WSMsgType, web
from edith_common import envelope
from edith_common.models import InputEvent
from edith_companion.voice.service import VoiceService

__all__ = ["VoiceTestServer"]


class VoiceTestServer:
    """`async with VoiceTestServer(engine, core=None, on_final=None) as srv: srv.url`"""

    def __init__(self, engine, *, core=None, on_final: Callable | None = None,
                 clock=None, tail_ms: int = 150):
        self.engine, self.core, self.on_final_cb = engine, core, on_final
        self.clock, self.tail_ms = clock, tail_ms
        self.received: list[Any] = []           # every text Envelope from the client
        self.binary: list[bytes] = []           # every binary frame from the client
        self.svc: VoiceService | None = None
        self._runner: web.AppRunner | None = None
        self.url = ""

    async def __aenter__(self):
        app = web.Application()
        app.router.add_get("/v1/ws", self._ws)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}/v1/ws"
        return self

    async def __aexit__(self, *exc):
        if self.svc is not None:
            await self.svc.close()
        await self._runner.cleanup()

    async def _ws(self, request):
        ws = web.WebSocketResponse(max_msg_size=0)
        await ws.prepare(request)
        lock = asyncio.Lock()

        async def down(kind: str, body) -> None:
            async with lock:
                if not ws.closed:
                    await ws.send_str(envelope.dumps(envelope.make(kind, body, "companion-test")))

        self.svc = VoiceService(self.engine, down, clock=self.clock, on_final=self.on_final_cb,
                                tail_ms=self.tail_ms)
        if self.core is not None:
            self.core.on_glasses_connect()
        svc, core = self.svc, self.core
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                self.binary.append(bytes(msg.data))
                await svc.on_audio(msg.data)
                continue
            if msg.type != WSMsgType.TEXT:
                continue
            env = envelope.parse(msg.data)
            self.received.append(env)
            t, b = env.type, env.body
            if t == "sys.hello":
                await down("sys.hello", {"role": "companion", "proto": [1]})
            elif t == "input.event":
                if core is not None:
                    core.on_input(InputEvent.model_validate(b.model_dump()))
                if b.kind in ("ptt_up", "bt_ptt_up"):
                    await svc.on_press_end()
            elif t == "voice.session.start":
                if core is not None:
                    core.on_voice_session(b)
                await svc.on_session_start(b)
            elif t == "voice.session.stop":
                if core is not None:
                    core.on_voice_session(b)
                await svc.on_session_stop(b)
            elif t == "hud.event" and core is not None:
                core.on_hud_event(b)
        await svc.reset()
        with contextlib.suppress(Exception):
            if core is not None:
                core.on_glasses_disconnect()
        return ws
