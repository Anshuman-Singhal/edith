"""Fake CoT router: UDP fan-out to every other peer, ping→pong, JSONL log, pong switch, TCP."""

from __future__ import annotations

import asyncio
import json
import time

from edith_common.clock import ScaledClock
from edith_common.ports import random_base
from edith_companion.tak import cot
from edith_companion.tak import events as E
from edith_tools.cot_router import CotRouter


class _Rx(asyncio.DatagramProtocol):
    def __init__(self):
        self.got: list[bytes] = []

    def datagram_received(self, data, addr):
        self.got.append(data)


def test_router_udp_fanout_pong_log_and_tcp(tmp_path):
    base = random_base()

    async def main():
        clock = ScaledClock(time.time_ns(), 4.0)
        r = CotRouter(tmp_path / "log.jsonl", clock, base=base)
        await r.start()
        loop = asyncio.get_running_loop()
        peers = [await loop.create_datagram_endpoint(_Rx, local_addr=("127.0.0.1", 0))
                 for _ in range(3)]
        dest = ("127.0.0.1", r.udp_port)
        now = clock.now_ms()
        tm = cot.to_xml(E.build_teammate(2, now, 40.07, -88.63, 177.0, callsign="VIKING 1-2"))
        for tr, _ in peers:
            tr.sendto(b"<x/>" if tr is not peers[0][0] else tm.encode(), dest)
        await asyncio.sleep(0.1)
        peers[0][0].sendto(tm.encode(), dest)                     # now every peer is known
        ping = cot.to_xml(E.build_ping("companion-01", now)).encode()
        peers[1][0].sendto(ping, dest)
        await asyncio.sleep(0.1)
        r.answer_pings = False
        peers[1][0].sendto(ping, dest)
        reader, writer = await asyncio.open_connection("127.0.0.1", r.tcp_port)
        writer.write(ping + b"\n")
        await writer.drain()
        await asyncio.sleep(0.1)
        r.answer_pings = True
        writer.write(ping + b"\n")
        pong = await asyncio.wait_for(reader.readuntil(b"</event>"), 2)
        peers[0][0].sendto(tm.encode(), dest)
        tcp_fan = await asyncio.wait_for(reader.readuntil(b"</event>"), 2)
        writer.close()
        await asyncio.sleep(0.1)
        await r.stop()
        return [p[1].got for p in peers], pong, tcp_fan

    got, pong, tcp_fan = asyncio.run(main())
    # peer 0's teammate PLI fans out to peers 1 and 2 (not back to 0); pings are not fanned out
    assert all(b"EDITH-SIM-tm-2" not in d for d in got[0])
    assert sum(b"EDITH-SIM-tm-2" in d for d in got[1]) >= 2
    pongs = [d for d in got[1] if b"t-x-c-t-r" in d]
    assert len(pongs) == 1                                         # second ping: switch off
    assert cot.parse(pongs[0]).uid == "EDITH-companion-01-ping"
    assert cot.parse(pong.strip()).type == "t-x-c-t-r"
    assert b"EDITH-SIM-tm-2" in tcp_fan
    recs = [json.loads(x) for x in (tmp_path / "log.jsonl").read_text().splitlines()]
    assert {r["type"] for r in recs if r.get("fmt") == "xml"} >= {"a-f-G-U-C", "t-x-c-t"}
    assert any(r.get("fmt") == "bad" for r in recs)                # junk is logged, not fatal
    assert all("t_ms" in r and "peer" in r for r in recs)
