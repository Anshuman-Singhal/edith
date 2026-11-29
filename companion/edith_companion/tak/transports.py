"""CoT transports: `mesh` (field multicast 239.2.3.1:6969, L7), `mesh-emu` (UDP :16968 ⇄
linkshaper `tak` :16969 ⇄ fake router :18088, C54), `tcp` (fake router / OTS :18087) and
`memory` (in-process test double). Every port comes from `edith_common.ports.port(...)`.

A transport delivers inbound datagrams/events to `on_packet(data: bytes)` and reports socket
loss to `on_down()`. `send(data)` never blocks.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import struct
from collections.abc import Callable

from edith_common.ports import TAK_MCAST_GROUP, port

__all__ = ["Transport", "MemoryTransport", "MeshEmuTransport", "MeshTransport", "TcpTransport",
           "make_transport", "split_xml_stream"]

log = logging.getLogger("edith.tak.transport")
OnPacket = Callable[[bytes], None]


class Transport:
    name = "base"

    def __init__(self) -> None:
        self.on_packet: OnPacket = lambda _d: None
        self.on_down: Callable[[], None] = lambda: None
        self.sent = 0

    async def start(self, on_packet: OnPacket, on_down: Callable[[], None] | None = None) -> None:
        self.on_packet = on_packet
        if on_down:
            self.on_down = on_down

    def send(self, data: bytes) -> None:
        raise NotImplementedError

    async def stop(self) -> None:
        pass


class MemoryTransport(Transport):
    """Records every sent payload in `.out`; `inject(data)` simulates an inbound packet."""

    name = "memory"

    def __init__(self) -> None:
        super().__init__()
        self.out: list[bytes] = []

    def send(self, data: bytes) -> None:
        self.sent += 1
        self.out.append(data)

    def inject(self, data: bytes) -> None:
        self.on_packet(data)


class _Dgram(asyncio.DatagramProtocol):
    def __init__(self, cb: OnPacket):
        self.cb = cb

    def datagram_received(self, data: bytes, addr) -> None:
        self.cb(data)

    def error_received(self, exc: Exception) -> None:  # ICMP unreachable etc.: not fatal
        log.debug("udp error: %s", exc)


class MeshEmuTransport(Transport):
    name = "mesh-emu"

    def __init__(self, host: str = "127.0.0.1", base: int | None = None):
        super().__init__()
        self.host = host
        self.bind = (host, port("mesh_emu_companion", base=base))
        self.dest = (host, port("mesh_emu_shaper", base=base))
        self._tr: asyncio.DatagramTransport | None = None

    async def start(self, on_packet, on_down=None) -> None:
        await super().start(on_packet, on_down)
        loop = asyncio.get_running_loop()
        self._tr, _ = await loop.create_datagram_endpoint(lambda: _Dgram(self.on_packet),
                                                          local_addr=self.bind)

    def send(self, data: bytes) -> None:
        if self._tr is not None:
            self.sent += 1
            self._tr.sendto(data, self.dest)

    async def stop(self) -> None:
        if self._tr is not None:
            self._tr.close()
            self._tr = None


class MeshTransport(Transport):
    """Field mesh: UDP multicast with loopback on (so a single host sees its own traffic,
    which the service filters out by uid)."""

    name = "mesh"

    def __init__(self, group: str = TAK_MCAST_GROUP, iface: str = "0.0.0.0",
                 base: int | None = None, ttl: int = 1):
        super().__init__()
        self.group, self.iface, self.ttl = group, iface, ttl
        self.port = port("tak_mcast", base=base)
        self._tr: asyncio.DatagramTransport | None = None

    def _socket(self) -> socket.socket:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        s.bind(("", self.port))
        mreq = struct.pack("4s4s", socket.inet_aton(self.group), socket.inet_aton(self.iface))
        s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, self.ttl)
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        if self.iface != "0.0.0.0":
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(self.iface))
        s.setblocking(False)
        return s

    async def start(self, on_packet, on_down=None) -> None:
        await super().start(on_packet, on_down)
        loop = asyncio.get_running_loop()
        self._tr, _ = await loop.create_datagram_endpoint(lambda: _Dgram(self.on_packet),
                                                          sock=self._socket())

    def send(self, data: bytes) -> None:
        if self._tr is not None:
            self.sent += 1
            self._tr.sendto(data, (self.group, self.port))

    async def stop(self) -> None:
        if self._tr is not None:
            self._tr.close()
            self._tr = None


def split_xml_stream(buf: bytearray) -> list[bytes]:
    """Pop every complete `<event ...>...</event>` from a TCP byte buffer (in place)."""
    out = []
    while (i := buf.find(b"</event>")) >= 0:
        j = i + len(b"</event>")
        chunk = bytes(buf[:j]).strip()
        del buf[:j]
        k = chunk.find(b"<?xml")
        k = k if k >= 0 else chunk.find(b"<event")
        if k >= 0:
            out.append(chunk[k:])
    return out


class TcpTransport(Transport):
    """Plain TCP CoT client with reconnect (fake router :18087, OTS plain later)."""

    name = "tcp"

    def __init__(self, host: str = "127.0.0.1", base: int | None = None,
                 reconnect_s: float = 0.5):
        super().__init__()
        self.addr = (host, port("cot_router_tcp", base=base))
        self.reconnect_s = reconnect_s
        self._writer: asyncio.StreamWriter | None = None
        self._task: asyncio.Task | None = None
        self.connected = asyncio.Event()

    async def start(self, on_packet, on_down=None) -> None:
        await super().start(on_packet, on_down)
        self._task = asyncio.create_task(self._run())
        try:
            await asyncio.wait_for(self.connected.wait(), 2.0)
        except TimeoutError:
            log.warning("TAK tcp: no connection to %s:%d yet", *self.addr)

    async def _run(self) -> None:
        while True:
            try:
                reader, self._writer = await asyncio.open_connection(*self.addr)
                self.connected.set()
                buf = bytearray()
                while chunk := await reader.read(65536):
                    buf += chunk
                    for ev in split_xml_stream(buf):
                        self.on_packet(ev)
            except (OSError, asyncio.IncompleteReadError) as e:
                log.debug("TAK tcp: %s", e)
            except asyncio.CancelledError:
                break
            except Exception:  # never let one bad event end the reader: drop and reconnect
                log.exception("TAK tcp reader failed; reconnecting")
            if self._writer is not None:
                self._writer.close()
                self._writer = None
            if self.connected.is_set():
                self.connected.clear()
                self.on_down()
            await asyncio.sleep(self.reconnect_s)

    def send(self, data: bytes) -> None:
        if self._writer is not None and not self._writer.is_closing():
            self.sent += 1
            self._writer.write(data + b"\n")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if self._writer is not None:
            self._writer.close()


def make_transport(name: str, host: str = "127.0.0.1", base: int | None = None,
                   iface: str = "0.0.0.0") -> Transport:
    if name == "mesh-emu":
        return MeshEmuTransport(host, base)
    if name == "tcp":
        return TcpTransport(host, base)
    if name == "mesh":
        return MeshTransport(iface=iface, base=base)
    if name == "memory":
        return MemoryTransport()
    raise ValueError(f"unknown TAK transport {name!r} (mesh|mesh-emu|tcp|memory)")
