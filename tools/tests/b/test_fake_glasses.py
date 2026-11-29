"""FakeGlasses when the companion goes away (RUN-3) and its public send API (REPO-13)."""

from __future__ import annotations

import asyncio

import pytest
from edith_companion.bus import Bus
from edith_companion.config import CompanionConfig
from edith_companion.gateway import Gateway
from edith_companion.world import World
from edith_tools.fake_glasses import FakeGlasses


async def _up():
    cfg = CompanionConfig(ws_port=0, http_port=0)
    gw = Gateway(cfg, Bus(), World())
    await gw.start()
    fg = FakeGlasses(gw.ws_url, cfg.token)
    await fg.connect(3.0)
    return gw, fg


def test_flush_and_say_fail_fast_after_the_companion_goes_away():
    async def go():
        gw, fg = await _up()
        assert not fg.closed
        await gw.stop()                               # "the companion crashed"
        for _ in range(50):
            if fg.closed:
                break
            await asyncio.sleep(0.05)
        assert fg.closed
        with pytest.raises(ConnectionError):
            fg.say("drone one scout nai one")
        with pytest.raises(ConnectionError):          # raises, never blocks
            await asyncio.wait_for(fg.flush(), 2.0)
        await fg.close()

    asyncio.run(go())


def test_writer_error_closes_and_unblocks_flush():
    async def go():
        gw, fg = await _up()
        fg.enqueue("hud.event", {"kind": "card_shown", "ref": "p1", "ts_ms": 0})
        await fg.flush()
        assert fg.sent[-1].type == "hud.event"
        await fg.send_binary(b"\x00\x00")             # a malformed frame is the gateway's call
        async def boom(_data):
            raise ConnectionResetError("Cannot write to closing transport")

        fg._ws.send_str = boom                        # the socket dies under the writer
        fg.enqueue("hud.event", {"kind": "card_cleared", "ref": "p1", "ts_ms": 0})
        with pytest.raises(ConnectionError):
            await asyncio.wait_for(fg.flush(), 2.0)
        assert fg.closed and fg.error
        await fg.close()
        await gw.stop()

    asyncio.run(go())
