"""TAK `LinkMonitor` and SQLite outbox (interfaces §7 "Link monitor and outbox", C54, C99).

| Transport | Keepalive | lost when | ok when |
|---|---|---|---|
| mesh-emu | `t-x-c-t` 1 Hz | no inbound packet for 3 s | any inbound packet |
| tcp | `t-x-c-t` every 3 s | 2 consecutive missed `t-x-c-t-r` (or socket down) | a reply arrives |
| mesh | none | no peer CoT for 12 s (config) | any peer CoT |
| memory | none (test double) | never | always |

Times are ScaledClock epoch ms supplied by the caller (the monitor holds no clock).
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable

__all__ = ["LinkMonitor", "Outbox", "PLI_KINDS"]

log = logging.getLogger("edith.tak.link")

PLI_KINDS = frozenset({"self", "asset", "spi"})


class LinkMonitor:
    PING_S = {"mesh-emu": 1.0, "tcp": 3.0}

    def __init__(self, mode: str, now_ms: int, *, mesh_lost_after_s: float = 12.0,
                 on_change: Callable[[str, int], None] | None = None):
        self.mode = mode
        self.on_change = on_change
        self.state = "ok" if mode == "memory" else "lost"
        self.changed_ms = now_ms
        self.started_ms = now_ms
        self.last_inbound_ms: int | None = None
        self.misses = 0
        self._outstanding = False
        self.lost_after_s = {"mesh-emu": 3.0, "tcp": 2 * 3.0, "mesh": mesh_lost_after_s}.get(mode, 0.0)

    @property
    def ping_interval_s(self) -> float | None:
        return self.PING_S.get(self.mode)

    def _set(self, state: str, now_ms: int) -> None:
        if state != self.state:
            self.state, self.changed_ms = state, now_ms
            log.info("TAK link %s (%s) at %d", state, self.mode, now_ms)
            if self.on_change:
                self.on_change(state, now_ms)

    def on_inbound(self, kind: str, now_ms: int) -> None:
        """`kind`: "pong" (t-x-c-t-r) or "cot" (peer CoT; own echoes must not be passed)."""
        if self.mode in ("mesh-emu", "mesh"):
            self.last_inbound_ms = now_ms
            self._set("ok", now_ms)
        elif self.mode == "tcp" and kind == "pong":
            self.misses, self._outstanding = 0, False
            self.last_inbound_ms = now_ms
            self._set("ok", now_ms)

    def on_ping_sent(self, now_ms: int) -> None:
        if self.mode != "tcp":
            return
        if self._outstanding:
            self.misses += 1
            if self.misses >= 2:
                self._set("lost", now_ms)
        self._outstanding = True

    def force_lost(self, now_ms: int) -> None:
        self.misses, self._outstanding = 0, False
        self._set("lost", now_ms)

    def deadline_ms(self) -> int | None:
        """When silence-based modes turn `lost` if nothing arrives (None if not applicable)."""
        if self.mode not in ("mesh-emu", "mesh") or self.state != "ok":
            return None
        ref = self.last_inbound_ms if self.last_inbound_ms is not None else self.started_ms
        return ref + int(self.lost_after_s * 1000)

    def check(self, now_ms: int) -> None:
        dl = self.deadline_ms()
        if dl is not None and now_ms >= dl:
            self._set("lost", now_ms)


class Outbox:
    """SQLite-backed outbox. Segment 0 = lookback (events sent just before detection),
    segment 1 = queue. PLI kinds are compacted to the latest per uid (in the queue only);
    every event keeps the bytes it was built with, so its original `time` is preserved.

    With a file `path` (the runtime uses ``$EDITH_RUN_DIR/tak_outbox.sqlite``) the queue survives
    a companion restart; rows already stale at open are dropped. Above `max_rows` the oldest
    `droppable` row (a machine `m-f` track update) goes first, then the oldest row of any kind."""

    def __init__(self, path: str = ":memory:", *, now_ms: int | None = None,
                 max_rows: int = 20_000):
        self.max_rows = max_rows
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS outbox (seq INTEGER PRIMARY KEY AUTOINCREMENT,"
                        " seg INTEGER, uid TEXT, kind TEXT, time_ms INTEGER, stale_ms INTEGER,"
                        " droppable INTEGER DEFAULT 0, data BLOB)")
        self.stats = {"enqueued": 0, "compacted": 0, "lookback": 0, "dropped_expired": 0,
                      "dropped_cap": 0, "flushed": 0}
        if now_ms is not None:
            cur = self.db.execute("DELETE FROM outbox WHERE stale_ms <= ?", (now_ms,))
            self.stats["dropped_expired"] += cur.rowcount

    def close(self) -> None:
        self.db.close()

    def enqueue(self, uid: str, kind: str, time_ms: int, stale_ms: int, data: bytes, *,
                droppable: bool = False) -> None:
        self.stats["enqueued"] += 1  # counted before compaction (C97)
        if kind in PLI_KINDS:
            cur = self.db.execute("DELETE FROM outbox WHERE seg=1 AND uid=? AND kind=?", (uid, kind))
            self.stats["compacted"] += cur.rowcount
        self.db.execute("INSERT INTO outbox (seg, uid, kind, time_ms, stale_ms, droppable, data)"
                        " VALUES (1, ?, ?, ?, ?, ?, ?)",
                        (uid, kind, time_ms, stale_ms, int(droppable), data))
        if len(self) > self.max_rows:
            row = (self.db.execute("SELECT seq FROM outbox WHERE droppable=1 ORDER BY seq LIMIT 1")
                   .fetchone() or self.db.execute("SELECT seq FROM outbox ORDER BY seq LIMIT 1")
                   .fetchone())
            self.db.execute("DELETE FROM outbox WHERE seq=?", row)
            self.stats["dropped_cap"] += 1
            if self.stats["dropped_cap"] == 1:
                log.warning("TAK outbox over %d rows: dropping the oldest", self.max_rows)

    def add_lookback(self, rows: list[tuple[str, str, int, int, bytes]]) -> None:
        self.stats["lookback"] += len(rows)
        self.db.executemany("INSERT INTO outbox (seg, uid, kind, time_ms, stale_ms, data) VALUES"
                            " (0, ?, ?, ?, ?, ?)", rows)

    def __len__(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]

    def drain(self, now_ms: int) -> list[tuple[str, str, bytes]]:
        """All unexpired `(uid, kind, data)`, lookback first, then the queue, each in enqueue
        order. The caller re-checks each against current state before sending."""
        rows = self.db.execute("SELECT stale_ms, uid, kind, data FROM outbox"
                               " ORDER BY seg, seq").fetchall()
        self.db.execute("DELETE FROM outbox")
        out = [(u, k, bytes(d)) for s, u, k, d in rows if s > now_ms]
        self.stats["dropped_expired"] += len(rows) - len(out)
        self.stats["flushed"] += len(out)
        return out
