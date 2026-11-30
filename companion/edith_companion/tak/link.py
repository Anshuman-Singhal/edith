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
import threading
from collections.abc import Callable
from typing import NamedTuple

from .guard import Provenance

__all__ = ["LinkMonitor", "Outbox", "PLI_KINDS", "Queued"]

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


class Queued(NamedTuple):
    """One outbox row taken for sending. `restored`: queued by an earlier process on the same
    file, so no in-memory track state describes it; `prov` is what was stored with the row.
    `retracted`: a delete/retract of the same uid is queued after it. `last_gone`: the last
    restored row of its uid was stored friend-associated or dismissed."""

    uid: str
    kind: str
    data: bytes
    prov: Provenance
    restored: bool = False
    seq: int = 0
    retracted: bool = False
    last_gone: bool = False


class Outbox:
    """SQLite-backed outbox. Segment 0 = lookback (events sent just before detection),
    segment 1 = queue. PLI kinds are compacted to the latest per uid (in the queue only);
    every event keeps the bytes it was built with, so its original `time` is preserved, and
    the provenance it was emitted with (source, association, dismissal), so a restarted
    service can re-check it without the old track state (R2-1).

    With a file `path` (the runtime passes ``<run_dir>/tak_outbox.sqlite``) the queue survives
    a companion restart; rows already stale at open are dropped, and stale rows are pruned every
    `PRUNE_EVERY` enqueues. Above `max_rows` the oldest `droppable` row (a machine `m-f` track
    update) goes first, then the oldest row of any kind. Enqueue is O(log n) (indexed, with a
    Python row count) and WAL checkpoints run on a helper thread, so a full outbox costs the
    event loop well under 1 ms per event (R2-6).

    Sending is `take()` (the next batch, marked in flight) → send → `done(seqs)` (deleted only
    then); `release()` returns unsent in-flight rows to the queue. Rows in flight when the
    process died are queued again at open, so a crash mid-flush loses nothing."""

    PRUNE_EVERY = 256
    COLS = ("seg INTEGER, uid TEXT, kind TEXT, time_ms INTEGER, stale_ms INTEGER,"
            " droppable INTEGER DEFAULT 0, src TEXT, assoc TEXT, track_id TEXT,"
            " dismissed INTEGER DEFAULT 0, data BLOB, inflight INTEGER DEFAULT 0")

    def __init__(self, path: str = ":memory:", *, now_ms: int | None = None,
                 max_rows: int = 20_000):
        self.max_rows = max_rows
        self.db = db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        self._stop = threading.Event()
        if path != ":memory:":  # WAL checkpoints (~6 ms each) run on a thread, not the loop
            db.execute("PRAGMA wal_autocheckpoint=0")
            threading.Thread(target=self._checkpointer, args=(path,), daemon=True,
                             name="tak-outbox-ckpt").start()
        cols = {r[1] for r in db.execute("PRAGMA table_info(outbox)")}
        if cols and "dismissed" not in cols:  # pre-R2-1 file: rows carry no provenance
            log.warning("TAK outbox %s has no provenance columns: discarding it", path)
            db.execute("DROP TABLE outbox")
        elif cols and "inflight" not in cols:
            db.execute("ALTER TABLE outbox ADD COLUMN inflight INTEGER DEFAULT 0")
        db.execute(f"CREATE TABLE IF NOT EXISTS outbox (seq INTEGER PRIMARY KEY AUTOINCREMENT,"
                   f" {self.COLS})")
        db.execute("CREATE INDEX IF NOT EXISTS outbox_uid ON outbox (uid, kind, seg)")
        db.execute("CREATE INDEX IF NOT EXISTS outbox_drop ON outbox (droppable, seq)")
        db.execute("CREATE INDEX IF NOT EXISTS outbox_stale ON outbox (stale_ms)")
        db.execute("CREATE INDEX IF NOT EXISTS outbox_next ON outbox (inflight, seg, seq)")
        db.execute("UPDATE outbox SET inflight=0 WHERE inflight=1")  # a crash mid-flush
        self.stats = {"enqueued": 0, "compacted": 0, "lookback": 0, "dropped_expired": 0,
                      "dropped_cap": 0, "flushed": 0, "restored": 0}
        self._n = 0
        if now_ms is not None:
            self._prune(now_ms)
        self._n = db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
        self.stats["restored"] = self._n
        self._first_seq = db.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM outbox").fetchone()[0]
        # uid -> the last restored row of that uid was friend-associated or dismissed (R2-1);
        # SQLite takes the bare columns from the row that holds the MAX
        self._last_gone = {u: bool(a) or bool(d) for u, a, d, _ in db.execute(
            "SELECT uid, assoc, dismissed, MAX(seg * 4294967296 + seq) FROM outbox GROUP BY uid")}
        self._since_prune = 0

    def close(self) -> None:
        self._stop.set()
        self.db.close()

    def _checkpointer(self, path: str) -> None:
        db = sqlite3.connect(path, isolation_level=None)
        try:
            while not self._stop.wait(0.5):
                db.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except sqlite3.Error as e:  # pragma: no cover - the file went away
            log.warning("TAK outbox checkpoint stopped: %s", e)
        finally:
            db.close()

    def _prune(self, now_ms: int) -> None:
        cur = self.db.execute("DELETE FROM outbox WHERE stale_ms <= ?", (now_ms,))
        self.stats["dropped_expired"] += cur.rowcount
        self._n -= cur.rowcount

    @staticmethod
    def _prov_cols(prov: Provenance) -> tuple:
        return prov.affiliation_src, prov.assoc_friend_uid, prov.track_id, int(prov.dismissed)

    def enqueue(self, uid: str, kind: str, time_ms: int, stale_ms: int, data: bytes, *,
                droppable: bool = False, prov: Provenance | None = None) -> None:
        """`time_ms` is the event's build time, i.e. now (used as the clock for pruning)."""
        self.stats["enqueued"] += 1  # counted before compaction (C97)
        if kind in PLI_KINDS:
            cur = self.db.execute("DELETE FROM outbox WHERE uid=? AND kind=? AND seg=1",
                                  (uid, kind))
            self.stats["compacted"] += cur.rowcount
            self._n -= cur.rowcount
        self.db.execute("INSERT INTO outbox (seg, uid, kind, time_ms, stale_ms, droppable, src,"
                        " assoc, track_id, dismissed, data) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (uid, kind, time_ms, stale_ms, int(droppable),
                         *self._prov_cols(prov or Provenance(kind)), data))
        self._n += 1
        self._since_prune += 1
        if self._since_prune >= self.PRUNE_EVERY:
            self._since_prune = 0
            self._prune(time_ms)
        if self._n > self.max_rows:
            row = (self.db.execute("SELECT seq FROM outbox WHERE droppable=1 ORDER BY seq LIMIT 1")
                   .fetchone() or self.db.execute("SELECT seq FROM outbox ORDER BY seq LIMIT 1")
                   .fetchone())
            self.db.execute("DELETE FROM outbox WHERE seq=?", row)
            self._n -= 1
            self.stats["dropped_cap"] += 1
            if self.stats["dropped_cap"] == 1:
                log.warning("TAK outbox over %d rows: dropping the oldest", self.max_rows)

    def add_lookback(self, rows: list[tuple[str, str, int, int, bytes, Provenance]]) -> None:
        self.stats["lookback"] += len(rows)
        self.db.executemany("INSERT INTO outbox (seg, uid, kind, time_ms, stale_ms, src, assoc,"
                            " track_id, dismissed, data) VALUES (0, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            [(u, k, t, s, *self._prov_cols(p), d) for u, k, t, s, d, p in rows])
        self._n += len(rows)

    def __len__(self) -> int:
        return self._n

    def take(self, now_ms: int, n: int = 500) -> list[Queued]:
        """The next `n` unexpired rows not in flight (lookback first, then the queue, each in
        enqueue order), now marked in flight. The caller re-checks each against current state,
        sends it, then calls `done()`."""
        self._prune(now_ms)
        rows = self.db.execute(
            "SELECT o.seq, o.uid, o.kind, o.src, o.assoc, o.track_id, o.dismissed, o.data,"
            " EXISTS (SELECT 1 FROM outbox d WHERE d.uid = o.uid AND d.kind IN"
            "  ('delete', 'retract') AND (d.seg, d.seq) > (o.seg, o.seq))"
            " FROM outbox o WHERE o.inflight = 0 ORDER BY o.seg, o.seq LIMIT ?", (n,)).fetchall()
        self._each("UPDATE outbox SET inflight=1 WHERE seq IN ({})", [r[0] for r in rows])
        self.stats["flushed"] += len(rows)
        out = []
        for seq, u, k, src, assoc, tid, dis, d, ret in rows:
            restored = seq < self._first_seq
            out.append(Queued(u, k, bytes(d), Provenance(k, src, assoc, tid, bool(dis)), restored,
                              seq, bool(ret), restored and self._last_gone.get(u, False)))
        return out

    def done(self, seqs: list[int]) -> None:
        """Delete rows that were sent (or dropped by the re-check)."""
        self._n -= self._each("DELETE FROM outbox WHERE seq IN ({})", seqs)

    def _each(self, sql: str, seqs: list[int]) -> int:
        """One statement (one transaction) per 500 seqs; returns the rows changed."""
        n = 0
        for i in range(0, len(seqs), 500):
            part = seqs[i:i + 500]
            n += self.db.execute(sql.format(",".join("?" * len(part))), part).rowcount
        return n

    def release(self) -> None:
        """Return every in-flight row to the queue (a flush that stopped early)."""
        self.db.execute("UPDATE outbox SET inflight=0 WHERE inflight=1")
