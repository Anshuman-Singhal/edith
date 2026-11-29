"""Gateway review round 1: supervised HUD loop (RUN-1), slow/dead clients (RUN-2, SAF-4),
browser Origin refusal (SAF-7, L30), shared PTT window (SAF-17), token file (L30)."""

from __future__ import annotations

import asyncio
import base64
import os
import socket
import stat
import struct
import time

import aiohttp
import pytest
from edith_common import envelope
from edith_common.clock import ScaledClock
from edith_companion.bus import Bus
from edith_companion.config import CompanionConfig
from edith_companion.gateway import Gateway, auth
from edith_companion.world import MinimalHudProjector, World
from edith_tools.fake_glasses import HELLO_FIELDS, FakeGlasses


def run(coro, t=30):
    asyncio.run(asyncio.wait_for(coro, t))


def _gw(tmp_path, projector=None, **kw):
    cfg = CompanionConfig(ws_port=0, http_port=0, run_dir=tmp_path, **kw)
    bus = Bus()
    world = World(bus=bus)
    return cfg, bus, world, Gateway(cfg, bus, world, ScaledClock(time.time_ns(), 1.0),
                                    projector=projector)


# ------------------------------------------------------------------ RUN-1
class FlakyProjector(MinimalHudProjector):
    def __init__(self):
        super().__init__()
        self.n = 0
        self.fail_at: int | None = None

    def project(self, world, now_ms, seq):
        self.n += 1
        if self.fail_at is not None and self.n == self.fail_at:
            raise ValueError("one bad projection")
        return super().project(world, now_ms, seq)


def test_one_bad_projection_never_kills_the_hud_loop(tmp_path):
    proj = FlakyProjector()
    cfg, bus, _w, gw = _gw(tmp_path, projector=proj)
    errors = []
    bus.subscribe("task.error", lambda t, m: errors.append(m))

    async def go():
        await gw.start()
        fg = FakeGlasses(gw.ws_url, cfg.token)
        await fg.connect(3.0)
        await asyncio.sleep(0.6)
        proj.fail_at = proj.n + 1
        await asyncio.sleep(0.5)
        n0, t0 = len(fg.states), time.monotonic()
        await asyncio.sleep(2.0)
        rate = (len(fg.states) - n0) / (time.monotonic() - t0)
        await fg.close()
        await gw.stop()                              # never raises
        return rate

    async def main():
        return await go()

    rate = asyncio.run(asyncio.wait_for(main(), 20))
    assert rate >= 1.6, rate
    assert errors and errors[0]["task"] == "gateway.hud"


# ------------------------------------------------------------------ RUN-2 / SAF-4
def _ws_frame(text: str) -> bytes:
    data = text.encode()
    mask = os.urandom(4)
    n = len(data)
    hdr = bytes([0x81])
    if n < 126:
        hdr += bytes([0x80 | n])
    elif n < 65536:
        hdr += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        hdr += bytes([0x80 | 127]) + struct.pack(">Q", n)
    return hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data))


def _zombie(port: int, token: str) -> socket.socket:
    """Glasses that dropped off Wi-Fi without a FIN: hello, then never read or write again."""
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    s.connect(("127.0.0.1", port))
    key = base64.b64encode(os.urandom(16)).decode()
    s.sendall((f"GET /v1/ws HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
    hello = envelope.make("sys.hello", {"role": "glasses", "proto": [1], "token": token,
                                        **HELLO_FIELDS}, src="zombie")
    s.sendall(_ws_frame(hello.model_dump_json()))
    return s


def test_dead_client_is_reaped_and_never_stalls_the_others(tmp_path):
    cfg, bus, world, gw = _gw(tmp_path)
    closed: list[tuple[float, dict]] = []
    bus.subscribe("session.closed", lambda t, m: closed.append((time.monotonic(), m)))

    async def go():
        await gw.start()
        z = await asyncio.get_running_loop().run_in_executor(None, _zombie, gw.ws_port,
                                                             cfg.token)
        await asyncio.sleep(0.3)
        zid = next(s for s in gw.sessions.values() if s.role == "glasses").session_id
        world.teammates.update({f"tm{i}": {"lat": 39.95 + i * 1e-4, "lon": -75.19,
                                           "callsign": "X" * 30} for i in range(60)})
        fg = FakeGlasses(gw.ws_url, cfg.token)
        await fg.connect(3.0)
        t_open = time.monotonic()

        async def churn():
            while True:
                world.changed()
                await asyncio.sleep(0.1)

        ch = asyncio.create_task(churn())
        rates = []
        for _ in range(3):
            n0 = len(fg.states)
            await asyncio.sleep(2.0)
            rates.append((len(fg.states) - n0) / 2.0)
        # a broadcast (voice.final) must not block either
        b0 = time.monotonic()
        await gw.broadcast("voice.final", {"session_id": "s", "text": "x", "conf": None})
        dt_b = time.monotonic() - b0
        ch.cancel()
        z.close()
        await fg.close()
        await gw.stop()
        return zid, t_open, rates, dt_b

    zid, t_open, rates, dt_b = asyncio.run(asyncio.wait_for(go(), 40))
    assert min(rates) >= 2.0, rates
    assert dt_b < 0.1
    z = [(t, m) for t, m in closed if m["session_id"] == zid]
    assert z and z[0][0] - t_open < 6.0, (z, t_open)


def test_send_queue_overflow_closes_the_session(tmp_path):
    cfg, bus, _w, gw = _gw(tmp_path)
    slow = []
    bus.subscribe("gateway.slow_client", lambda t, m: slow.append(m))

    async def go():
        await gw.start()
        z = await asyncio.get_running_loop().run_in_executor(None, _zombie, gw.ws_port,
                                                             cfg.token)
        await asyncio.sleep(0.3)
        big = os.urandom(30_000).hex()                # incompressible
        for _ in range(gw.send_queue_max * 2):
            await gw.broadcast("voice.partial", {"session_id": "s", "text": big, "conf": None})
            await asyncio.sleep(0)
        await asyncio.sleep(0.5)
        n = len(gw.sessions)
        z.close()
        await gw.stop()
        return n

    assert asyncio.run(asyncio.wait_for(go(), 20)) == 0
    assert slow


# ------------------------------------------------------------------ SAF-7 / L30
def test_ws_with_a_browser_origin_is_refused(tmp_path):
    cfg, bus, _w, gw = _gw(tmp_path)

    async def go():
        await gw.start()
        try:
            async with aiohttp.ClientSession() as s:
                with pytest.raises(aiohttp.WSServerHandshakeError) as e:
                    await s.ws_connect(gw.ws_url, origin="http://evil.example")
                return e.value.status
        finally:
            await gw.stop()

    assert asyncio.run(go()) == 403


def test_token_file_written_mode_600(tmp_path):
    p = auth.write_token(tmp_path, "tok-abc")
    assert p.read_text().strip() == "tok-abc"
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    a, b = auth.new_token(), auth.new_token()
    assert a != b and len(a) >= 20
    assert auth.token_ok("tok", "tok") and not auth.token_ok("tok", "tik")
    assert not auth.token_ok(None, "tok") and not auth.token_ok("", "")


def test_default_config_has_no_fixed_token(tmp_path, monkeypatch):
    """R2-4: no well-known default token; the companion generates one (or takes EDITH_TOKEN)."""
    monkeypatch.delenv("EDITH_TOKEN", raising=False)
    assert CompanionConfig().token == ""
    a, *_ = _gw(tmp_path / "a")
    b, *_ = _gw(tmp_path / "b")
    assert a.token and b.token and a.token != b.token and "edith-dev" not in (a.token, b.token)
    monkeypatch.setenv("EDITH_TOKEN", "from-env-123")
    c, _bus, _w, gw = _gw(tmp_path / "c")
    assert c.token == "from-env-123" and not gw.token_generated


def test_empty_token_is_generated_and_written(tmp_path):
    cfg, _bus, _w, gw = _gw(tmp_path, token="")

    async def go():
        await gw.start()
        await gw.stop()

    asyncio.run(go())
    assert cfg.token and (tmp_path / "token").read_text().strip() == cfg.token


# ------------------------------------------------------------------ SAF-17
def test_bt_ptt_window_survives_a_temple_ptt_up(tmp_path):
    cfg, bus, _w, gw = _gw(tmp_path, allow_text_injection=True)
    finals = []
    bus.subscribe("voice.final", lambda t, m: finals.append(m))

    async def go():
        await gw.start()
        fg = FakeGlasses(gw.ws_url, cfg.token)
        await fg.connect(3.0)
        fg.enqueue("input.event", {"kind": "bt_ptt_down", "gesture_seq": 1, "pointer_count": 0,
                                    "held_ms": 0, "ctx": {}})
        fg.enqueue("input.event", {"kind": "ptt_down", "gesture_seq": 2, "pointer_count": 1,
                                    "held_ms": 300, "ctx": {}})
        fg.enqueue("input.event", {"kind": "ptt_up", "gesture_seq": 2, "pointer_count": 1})
        fg.enqueue("voice.session.start", {"session_id": "vs-bt", "trigger": "bt_ptt"})
        fg.enqueue("voice.text", {"session_id": "vs-bt", "text": "drone one return"})
        await fg.flush()
        await asyncio.sleep(0.2)
        await fg.close()
        await gw.stop()

    run(go())
    assert [f["text"] for f in finals] == ["drone one return"]


# ------------------------------------------------------------------ R2-1 / L33
def test_a_reconnect_of_the_same_device_closes_the_replaced_session(tmp_path):
    """A new `glasses` session closes the older `glasses` one (4409 replaced), so it never sits
    as a silent HUD; a `fake` client next to it is never replaced."""
    from edith_companion.gateway import CLOSE_REPLACED

    cfg, bus, _w, gw = _gw(tmp_path, token="tok-" + "a" * 20)
    opened, closed, replaced = [], [], []
    bus.subscribe("session.open", lambda _t, m: opened.append(m))
    bus.subscribe("session.closed", lambda _t, m: closed.append(m))
    bus.subscribe("gateway.replaced", lambda _t, m: replaced.append(m))

    async def go():
        await gw.start()
        old = FakeGlasses(gw.ws_url, cfg.token, role="glasses")
        await old.connect(3.0)
        dev = FakeGlasses(gw.ws_url, cfg.token)                    # role fake
        await dev.connect(3.0)
        new = FakeGlasses(gw.ws_url, cfg.token, role="glasses")
        await new.connect(3.0)
        t0 = time.monotonic()
        while not old.closed and time.monotonic() - t0 < 3:
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.2)
        try:
            assert old.closed and old.close_code == CLOSE_REPLACED
            assert not dev.closed and not new.closed
            assert [m["session_id"] for m in closed] == [opened[0]["session_id"]]
            assert replaced[0]["by"] == opened[2]["session_id"]
            assert sorted(s.role for s in gw.sessions.values()) == ["fake", "glasses"]
        finally:
            await dev.close()
            await new.close()
            await gw.stop()

    run(go())


# ------------------------------------------------------------------ runtime R2-4
class _SlowWs:
    """A WebSocket on a ~20 KiB/s link: every send takes len/20 KiB seconds."""

    closed = False

    def __init__(self):
        self.sent: list[str | bytes] = []

    async def _wire(self, frame):
        await asyncio.sleep(len(frame) / 20_480)
        self.sent.append(frame)

    send_str = send_bytes = _wire


def test_video_never_starves_hud_state_on_a_slow_link(tmp_path):
    """`video.down` at 10 fps × 6.6 KiB on a 20 KiB/s link: hud.state keeps flowing (≥2 Hz
    target, checked with a wide margin), video is coalesced, the session is never killed."""
    from edith_companion.gateway import Session

    cfg, _bus, _w, gw = _gw(tmp_path, token="tok-" + "b" * 20)

    async def go():
        ws = _SlowWs()
        s = Session("s1", "glasses", ws, None)
        gw.sessions["s1"] = s
        s.writer = asyncio.create_task(gw._writer(s))
        jpg = bytes(6_600)
        t0 = time.monotonic()
        i = 0
        while time.monotonic() - t0 < 2.0:
            await gw.send_binary({"stream": "video.down/drone1", "seq": i, "ts_ms": 0,
                                  "codec": "jpeg"}, jpg)
            if i % 5 == 0:
                await gw.push_hud()                       # the 2 Hz heartbeat
            i += 1
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.4)
        s.writer.cancel()
        return ws, s, i

    ws, s, n_video = asyncio.run(go())
    huds = [f for f in ws.sent if isinstance(f, str)]
    vids = [f for f in ws.sent if isinstance(f, bytes)]
    assert len(huds) >= 3, (len(huds), len(vids))         # every heartbeat got out (4 sent)
    assert len(vids) < n_video and not s.dead and not s.outq
    assert gw.stats["slow_closed"] == 0


def test_video_goes_only_to_sessions_that_draw_it(tmp_path):
    from edith_companion.gateway import Session

    _cfg, _bus, _w, gw = _gw(tmp_path, token="tok-" + "c" * 20)

    async def go():
        for sid, role in (("a", "glasses"), ("b", "fake")):
            gw.sessions[sid] = Session(sid, role, _SlowWs(), None)
        await gw.send_binary({"stream": "video.down/drone1", "seq": 0, "ts_ms": 0,
                              "codec": "jpeg"}, b"x")
        await gw.send_binary({"stream": "video.down/drone1", "seq": 1, "ts_ms": 0,
                              "codec": "jpeg"}, b"y")
        return gw.sessions

    ss = asyncio.run(go())
    assert list(ss["a"].video) == ["video.down/drone1"] and not ss["b"].video
