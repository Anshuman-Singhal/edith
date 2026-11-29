"""Fake CoT router (interfaces §5, §7; C54).

- UDP :18088 — fans every datagram out to every *other* peer that has sent to it (linkshaper
  `tak`, teammate sim, ...). Answers `t-x-c-t` with `t-x-c-t-r` (same uid) to the sender only.
- TCP :18087 — CoT XML stream per client; same fan-out (to UDP peers and other TCP clients)
  and ping answering.
- Logs everything received as JSONL (`t_ms` = ScaledClock ms at receipt, `proto`, `peer`,
  `uid`, `type`, `how`, `time`, `stale`, `remarks`, `xml`). Tests assert on this log.
- "Stop answering pings" switch: `router.answer_pings = False`, SIGUSR1 toggles it in the CLI.

    uv run python -m edith_tools.cot_router --log runs/<ts>/cot_router.jsonl [--no-tcp]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import xml.etree.ElementTree as ET
from pathlib import Path

from edith_common.clock import ScaledClock
from edith_common.ports import port

__all__ = ["CotRouter", "summarize", "read_log", "main"]

log = logging.getLogger("edith.cot_router")
_MESH = b"\xbf\x01\xbf"


def _fmt(ms: int) -> str:
    import datetime as _dt

    d = _dt.datetime.fromtimestamp(ms // 1000, tz=_dt.UTC)
    return d.strftime("%Y-%m-%dT%H:%M:%S") + f".{ms % 1000:03d}Z"


def summarize(data: bytes) -> dict:
    """Best-effort header fields of one CoT payload (XML or TAK v1 mesh)."""
    try:
        if data[:3] == _MESH:
            import takproto

            e = takproto.parse_proto(bytearray(data)).cotEvent
            return {"fmt": "v1", "uid": e.uid, "type": e.type, "how": e.how,
                    "time": _fmt(e.sendTime), "stale": _fmt(e.staleTime), "remarks": None}
        root = ET.fromstring(data)
        if root.tag != "event":
            raise ValueError(f"not a CoT event: <{root.tag}>")
        rem = root.find("detail/remarks")
        return {"fmt": "xml", "uid": root.get("uid"), "type": root.get("type"),
                "how": root.get("how"), "time": root.get("time"), "stale": root.get("stale"),
                "remarks": None if rem is None else (rem.text or "")}
    except Exception as e:  # logged, not fatal
        return {"fmt": "bad", "error": str(e)}


def _pong(ping_uid: str, now_ms: int) -> bytes:
    t, st = _fmt(now_ms), _fmt(now_ms + 20_000)
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            f'<event version="2.0" uid="{ping_uid}" type="t-x-c-t-r" how="h-g-i-g-o" '
            f'time="{t}" start="{t}" stale="{st}">\n'
            f'<point lat="0.0000000" lon="0.0000000" hae="0.0" ce="9999999.0" le="9999999.0"/>\n'
            f"<detail>\n</detail>\n</event>").encode()


class _Udp(asyncio.DatagramProtocol):
    def __init__(self, router: CotRouter):
        self.r = router

    def datagram_received(self, data: bytes, addr) -> None:
        self.r._udp_in(data, addr)


class CotRouter:
    def __init__(self, log_path: str | Path | None = None, clock: ScaledClock | None = None,
                 host: str = "127.0.0.1", base: int | None = None, tcp: bool = True):
        self.clock = clock or ScaledClock.from_env()
        self.host = host
        self.udp_port = port("cot_router_udp", base=base)
        self.tcp_port = port("cot_router_tcp", base=base)
        self.use_tcp = tcp
        self.answer_pings = True
        self.records: list[dict] = []
        self.udp_peers: list[tuple] = []
        self.tcp_clients: list[asyncio.StreamWriter] = []
        self._log = open(log_path, "a", buffering=1) if log_path else None  # noqa: SIM115
        self._udp: asyncio.DatagramTransport | None = None
        self._srv: asyncio.base_events.Server | None = None

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self._udp, _ = await loop.create_datagram_endpoint(
            lambda: _Udp(self), local_addr=(self.host, self.udp_port))
        if self.use_tcp:
            self._srv = await asyncio.start_server(self._tcp_client, self.host, self.tcp_port)

    async def stop(self) -> None:
        if self._udp:
            self._udp.close()
        for w in self.tcp_clients:
            w.close()
        if self._srv:
            self._srv.close()
            await self._srv.wait_closed()
        if self._log:
            self._log.close()

    # ------------------------------------------------------------ core
    def _record(self, data: bytes, proto: str, peer) -> dict:
        rec = {"t_ms": self.clock.now_ms(), "proto": proto, "peer": str(peer), **summarize(data)}
        if rec.get("fmt") == "xml":
            rec["xml"] = data.decode("utf-8", "replace")
        self.records.append(rec)
        if self._log:
            self._log.write(json.dumps(rec) + "\n")
        return rec

    def _fanout(self, data: bytes, origin) -> None:
        for p in self.udp_peers:
            if p != origin and self._udp:
                self._udp.sendto(data, p)
        for w in self.tcp_clients:
            if w is not origin and not w.is_closing():
                w.write(data + b"\n")

    def _handle(self, data: bytes, proto: str, origin, reply) -> None:
        rec = self._record(data, proto, origin if proto == "udp" else "tcp")
        if rec.get("type") == "t-x-c-t":
            if self.answer_pings:
                reply(_pong(rec["uid"], self.clock.now_ms()))
            return
        if rec.get("type") == "t-x-c-t-r":
            return
        self._fanout(data, origin)

    def _udp_in(self, data: bytes, addr) -> None:
        if addr not in self.udp_peers:
            self.udp_peers.append(addr)
        self._handle(data, "udp", addr, lambda d: self._udp.sendto(d, addr))

    async def _tcp_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.tcp_clients.append(writer)
        buf = bytearray()
        try:
            while chunk := await reader.read(65536):
                buf += chunk
                while (i := buf.find(b"</event>")) >= 0:
                    j = i + len(b"</event>")
                    ev = bytes(buf[:j]).strip()
                    del buf[:j]
                    self._handle(ev, "tcp", writer, lambda d: writer.write(d + b"\n"))
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            if writer in self.tcp_clients:
                self.tcp_clients.remove(writer)
            writer.close()

    def drop_tcp_clients(self) -> None:
        for w in list(self.tcp_clients):
            w.close()


def read_log(path: str | Path) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="cot_router", description=__doc__.splitlines()[0])
    ap.add_argument("--log", default=None, help="JSONL log path (default: stdout summary only)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port-base", type=int, default=None)
    ap.add_argument("--no-tcp", action="store_true")
    ap.add_argument("--no-pong", action="store_true", help="start with ping answering off")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO)

    async def run() -> None:
        r = CotRouter(a.log, host=a.host, base=a.port_base, tcp=not a.no_tcp)
        r.answer_pings = not a.no_pong
        await r.start()

        def toggle() -> None:
            r.answer_pings = not r.answer_pings
            log.info("answer_pings=%s", r.answer_pings)

        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGUSR1, toggle)
        log.info("cot_router udp :%d tcp :%s", r.udp_port, r.tcp_port if r.use_tcp else "-")
        try:
            await asyncio.Event().wait()
        finally:
            await r.stop()

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
