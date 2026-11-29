"""Replay-WAV client: streams a WAV to the companion over the real WS protocol (interfaces §2–§3).

    uv run python -m edith_companion.voice.replay clip.wav [--url ws://127.0.0.1:7400/v1/ws]
        [--token T] [--fast] [--held-ms 300] [--ctx-proposal-id P] [--bt]

One press = `input.event ptt_down{held_ms, ctx}` → `voice.session.start{trigger: ptt}` → binary
`audio.up` frames (pcm_s16le 16 kHz mono, 20 ms; the first `held_ms` of audio, ≤500 ms, sent at
once with `preroll: true` like the glasses' ring buffer from finger DOWN, C46; the rest paced at
real time unless `--fast`) → `input.event ptt_up` → `voice.session.stop`, then it waits for that
session's `voice.final` and reports ptt_up → final latency. It answers `sys.ping`.
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aiohttp
import numpy as np

from edith_common import binframe, envelope
from edith_common.clock import ScaledClock
from edith_common.ports import port

from .asr import FRAME_SAMPLES, SR, float_to_pcm16

__all__ = ["ReplayClient", "PressResult", "default_url", "hello_body"]


def default_url() -> str:
    return f"ws://127.0.0.1:{port('ws')}/v1/ws"


def hello_body(token: str, role: str = "fake") -> dict:
    return {"role": role, "proto": [1], "token": token,
            "device": {"model": "replay-wav", "fingerprint": "edith/replay-wav", "sdk_int": 0},
            "display": {"win_w": 640, "win_h": 480, "eye_w": 640, "eye_h": 480, "eyes": "mono"},
            "input": {"ptt": "hold", "temple_confirm": False},
            "caps": {"inference": [], "camera": False, "tts": False}}


@dataclass
class PressResult:
    session_id: str
    final_text: str | None
    final_conf: float | None
    partials: list[str] = field(default_factory=list)
    frames: int = 0
    preroll_frames: int = 0
    up_to_final_ms: float | None = None      # wall ms, ptt_up sent -> voice.final received
    send_s: float = 0.0


class ReplayClient:
    def __init__(self, url: str | None = None, *, token: str = "dev", role: str = "fake",
                 src: str = "replay-wav", clock: ScaledClock | None = None):
        self.url = url or default_url()
        self.token, self.role, self.src = token, role, src
        self.clock = clock or ScaledClock.from_env()
        self.received: list[Any] = []             # every Envelope received, in order
        self._seq = itertools.count(1)
        self._aseq = itertools.count(0)
        self._gseq = itertools.count(1)
        self._new = asyncio.Event()
        self._sess: aiohttp.ClientSession | None = None
        self.ws: aiohttp.ClientWebSocketResponse | None = None
        self._reader: asyncio.Task | None = None
        self.hello: Any = None

    async def __aenter__(self) -> ReplayClient:
        await self.connect()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def connect(self, timeout: float = 5.0) -> None:
        self._sess = aiohttp.ClientSession()
        self.ws = await self._sess.ws_connect(self.url, heartbeat=None, max_msg_size=0)
        self._reader = asyncio.create_task(self._read())
        await self.send("sys.hello", hello_body(self.token, self.role))
        self.hello = await self.wait_for(lambda e: e.type == "sys.hello", timeout)

    async def close(self) -> None:
        if self._reader:
            self._reader.cancel()
        if self.ws is not None and not self.ws.closed:
            await self.ws.close()
        if self._sess is not None:
            await self._sess.close()

    async def send(self, type_: str, body: dict) -> None:
        env = envelope.make(type_, body, self.src, next(self._seq), clock=self.clock)
        await self.ws.send_str(envelope.dumps(env))

    async def _read(self) -> None:
        async for msg in self.ws:
            if msg.type != aiohttp.WSMsgType.TEXT:
                continue
            try:
                env = envelope.parse(msg.data)
            except Exception:  # noqa: BLE001 - a message we cannot parse is not ours to judge
                continue
            if env.type == "sys.ping":
                t = self.clock.now_ms()
                await self.send("sys.pong", {"t0_ms": env.body.t0_ms, "t1_ms": t, "t2_ms": t})
                continue
            self.received.append(env)
            self._new.set()

    async def wait_for(self, pred, timeout: float = 10.0, start: int = 0):
        deadline = time.monotonic() + timeout
        i = start
        while True:
            while i < len(self.received):
                if pred(self.received[i]):
                    return self.received[i]
                i += 1
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("no matching message")
            self._new.clear()
            try:
                await asyncio.wait_for(self._new.wait(), left)
            except TimeoutError:
                pass

    async def input(self, kind: str, **kw) -> None:
        await self.send("input.event", {"kind": kind, "gesture_seq": next(self._gseq),
                                        "pointer_count": 1, **kw})

    async def hud_event(self, kind: str, ref: str) -> None:
        await self.send("hud.event", {"kind": kind, "ref": ref, "ts_ms": self.clock.now_ms()})

    async def press(self, pcm: np.ndarray | bytes, *, ctx_proposal_id: str | None = None,
                    held_ms: int = 300, realtime: bool = True, bt: bool = False,
                    session_id: str | None = None, wait_final: float | None = 15.0
                    ) -> PressResult:
        """One PTT press carrying `pcm` (float32 or pcm_s16le @16 kHz)."""
        raw = float_to_pcm16(pcm) if isinstance(pcm, np.ndarray) else bytes(pcm)
        fb = FRAME_SAMPLES * 2
        frames = [raw[i:i + fb] for i in range(0, len(raw), fb)]
        if frames and len(frames[-1]) < fb:
            frames[-1] = frames[-1] + bytes(fb - len(frames[-1]))
        n_pre = min(len(frames), min(held_ms, 500) // 20)
        sid = session_id or f"vs-{uuid.uuid4().hex[:12]}"
        ctx = {"proposal_id": ctx_proposal_id} if ctx_proposal_id else {}
        mark = len(self.received)
        t0 = time.perf_counter()
        await self.input("bt_ptt_down" if bt else "ptt_down", held_ms=held_ms, ctx=ctx)
        await self.send("voice.session.start", {"session_id": sid,
                                                "trigger": "bt_ptt" if bt else "ptt"})
        t_next = time.perf_counter()
        for i, fr in enumerate(frames):
            pre = i < n_pre
            hdr = {"stream": "audio.up", "seq": next(self._aseq), "ts_ms": self.clock.now_ms(),
                   "codec": "pcm_s16le", "sr": SR, "ch": 1, "preroll": pre}
            await self.ws.send_bytes(binframe.pack(hdr, fr))
            if realtime and not pre:
                t_next += 0.02
                d = t_next - time.perf_counter()
                if d > 0:
                    await asyncio.sleep(d)
        send_s = time.perf_counter() - t0
        t_up = time.perf_counter()
        await self.input("bt_ptt_up" if bt else "ptt_up")
        await self.send("voice.session.stop", {"session_id": sid,
                                               "trigger": "bt_ptt" if bt else "ptt"})
        res = PressResult(sid, None, None, frames=len(frames), preroll_frames=n_pre,
                          send_s=send_s)
        if wait_final:
            fin = await self.wait_for(lambda e: e.type == "voice.final"
                                      and e.body.session_id == sid, wait_final, mark)
            res.up_to_final_ms = (time.perf_counter() - t_up) * 1000
            res.final_text, res.final_conf = fin.body.text, fin.body.conf
        res.partials = [e.body.text for e in self.received[mark:]
                        if e.type == "voice.partial" and e.body.session_id == sid]
        return res


async def _main(a) -> int:
    from .synth import read_wav

    pcm = read_wav(a.wav)
    async with ReplayClient(a.url, token=a.token) as c:
        r = await c.press(pcm, ctx_proposal_id=a.ctx_proposal_id, held_ms=a.held_ms,
                          realtime=not a.fast, bt=a.bt)
    print(json.dumps(r.__dict__, indent=1))
    return 0 if r.final_text is not None else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("wav", type=Path)
    ap.add_argument("--url", default=None)
    ap.add_argument("--token", default="dev")
    ap.add_argument("--held-ms", type=int, default=300)
    ap.add_argument("--ctx-proposal-id", default=None)
    ap.add_argument("--bt", action="store_true", help="press with the BT PTT key")
    ap.add_argument("--fast", action="store_true", help="send audio as fast as possible")
    a = ap.parse_args(argv)
    try:
        return asyncio.run(_main(a))
    except (OSError, aiohttp.ClientError, TimeoutError) as e:
        print(f"replay: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
