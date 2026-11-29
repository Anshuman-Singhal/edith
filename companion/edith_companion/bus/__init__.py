"""In-process asyncio pub/sub bus (PLAN §3.1). Modules compose over it.

    bus = Bus()
    bus.subscribe("asset.*", handler)          # sync or async callable(topic, msg)
    sub = bus.queue("hud.*")                   # asyncio.Queue of (topic, msg)
    bus.publish("asset.state", asset_state)

Patterns: an exact topic, a prefix ending in ".*", or "*" for everything. Handlers run in
publish order; a failing handler is logged and never breaks the publisher. Topics in use:

| topic | payload |
|---|---|
| `glasses.<type>` | inbound gateway `Envelope` (`glasses.input.event`, `glasses.voice.text`, ...) |
| `session.open` / `session.closed` | `{session_id, role}` (I4: drop live proposals on close) |
| `voice.final` | `VoiceFinal`-shaped dict from text injection or ASR |
| `asset.state` | `AssetState` (world model keeps the latest per asset) |
| `asset.link` | `{asset_id, state, prev, t_ms}` |
| `asset.execution` | `Execution` |
| `outbound.blocked` | `{asset_id, msg_type, msgid, reason}` |
| `hud.dirty` | None (world changed; gateway pushes `hud.state` at ≤10 Hz) |
| `alert.created` / `track.update` | eventlog join records (C87) |
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Callable
from typing import Any

__all__ = ["Bus", "matches"]

log = logging.getLogger("edith.bus")


def matches(pattern: str, topic: str) -> bool:
    if pattern == "*" or pattern == topic:
        return True
    return pattern.endswith(".*") and topic.startswith(pattern[:-1])


class Bus:
    def __init__(self) -> None:
        self._subs: list[tuple[str, Callable[[str, Any], Any]]] = []
        self._tasks: set[asyncio.Task] = set()
        self.counts: dict[str, int] = {}

    def subscribe(self, pattern: str, handler: Callable[[str, Any], Any]) -> Callable[[], None]:
        entry = (pattern, handler)
        self._subs.append(entry)

        def unsubscribe() -> None:
            if entry in self._subs:
                self._subs.remove(entry)

        return unsubscribe

    def queue(self, pattern: str, maxsize: int = 0) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize)

        def put(topic: str, msg: Any) -> None:
            try:
                q.put_nowait((topic, msg))
            except asyncio.QueueFull:
                log.warning("bus queue full for %s; dropping %s", pattern, topic)

        self.subscribe(pattern, put)
        return q

    def publish(self, topic: str, msg: Any = None) -> None:
        self.counts[topic] = self.counts.get(topic, 0) + 1
        for pattern, handler in list(self._subs):
            if not matches(pattern, topic):
                continue
            try:
                r = handler(topic, msg)
                if inspect.isawaitable(r):
                    t = asyncio.ensure_future(r)
                    self._tasks.add(t)
                    t.add_done_callback(self._done)
            except Exception:  # noqa: BLE001 - a subscriber never breaks the publisher
                log.exception("bus handler for %s failed on %s", pattern, topic)

    def _done(self, t: asyncio.Task) -> None:
        self._tasks.discard(t)
        if not t.cancelled() and t.exception() is not None:
            log.error("bus async handler failed", exc_info=t.exception())

    async def drain(self) -> None:
        """Wait for async handlers spawned so far (tests)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
