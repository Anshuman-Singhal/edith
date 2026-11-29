"""Append-only JSONL event log in `runs/<ts>/events.jsonl` (PLAN §3.1, I5, C87).

Every line is one JSON object `{"t_ms": <ScaledClock ms>, "kind": "<topic>", ...fields}`,
flushed per write so readers in other processes see it at once. Records the runner's
alert-to-entity join needs (sim §5.1):

- `alert.created {alert_id, track_id}`
- `track.update {track_id, det_ids}`

Readers: `read_events(path)` tolerates a partial last line (architect r4 nit 3) and
`EventTail(path).poll()` returns only complete new lines, keeping the partial tail for the next
poll, so the runner can re-poll until `track.update` arrives.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from edith_common.clock import ScaledClock
from pydantic import BaseModel

__all__ = ["EventLog", "EventTail", "read_events", "track_det_ids", "DEFAULT_TOPICS"]

FILENAME = "events.jsonl"
# Bus topics the companion logs by default (I5: every transition is in the event log).
DEFAULT_TOPICS = ("session.*", "glasses.input.event", "glasses.voice.*", "glasses.hud.event",
                  "voice.*", "intent.*", "proposal.*", "confirmation.*", "safety.*",
                  "asset.link", "asset.execution", "asset.mode", "asset.configure",
                  "outbound.*", "alert.*", "track.*", "feedback.*", "tak.*", "ui.*",
                  "gateway.slow_client", "gateway.refused", "task.error")


def _jsonable(v: Any) -> Any:
    if isinstance(v, BaseModel):
        return v.model_dump(mode="json")
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [_jsonable(x) for x in v]
    if isinstance(v, Path):
        return str(v)
    return v


class EventLog:
    def __init__(self, run_dir: str | Path, clock: ScaledClock | None = None,
                 filename: str = FILENAME) -> None:
        self.dir = Path(run_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / filename
        self.clock = clock or ScaledClock.from_env()
        self._f = self.path.open("a", encoding="utf-8")
        self._lock = threading.Lock()
        self.n = 0

    def write(self, kind: str, body: Any = None, /, **fields: Any) -> dict:
        rec: dict[str, Any] = {"t_ms": self.clock.now_ms(), "kind": kind}
        if body is not None:
            b = _jsonable(body)
            if isinstance(b, dict) and "kind" not in b and "t_ms" not in b:
                rec.update(b)
            else:
                rec["body"] = b
        rec.update(_jsonable(fields))
        rec["kind"] = kind  # a payload field named `kind` never overrides the record kind
        line = json.dumps(rec, separators=(",", ":"), ensure_ascii=False, default=str)
        with self._lock:
            self._f.write(line + "\n")
            self._f.flush()
            self.n += 1
        return rec

    def alert_created(self, alert_id: str, track_id: str | None, **kw: Any) -> dict:
        return self.write("alert.created", alert_id=alert_id, track_id=track_id, **kw)

    def track_update(self, track_id: str, det_ids: Iterable[str], **kw: Any) -> dict:
        return self.write("track.update", track_id=track_id, det_ids=list(det_ids), **kw)

    def attach(self, bus, topics: Iterable[str] = DEFAULT_TOPICS) -> None:
        """Log every message on the given bus topic patterns."""
        for pattern in topics:
            bus.subscribe(pattern, self._on_bus)

    def _on_bus(self, topic: str, msg: Any) -> None:
        if topic in ("alert.created", "track.update") and isinstance(msg, dict):
            self.write(topic, **msg)
            return
        if isinstance(msg, BaseModel) and hasattr(msg, "type") and hasattr(msg, "body"):
            self.write(topic, body=msg.body, src=msg.src, seq=msg.seq, wire_ts_ms=msg.ts_ms)
        else:
            self.write(topic, body=msg)

    def close(self) -> None:
        with self._lock:
            if not self._f.closed:
                self._f.close()


def _parse_lines(text: str) -> tuple[list[dict], str]:
    """Complete lines -> records; returns the trailing partial line unparsed."""
    *lines, rest = text.split("\n")
    out: list[dict] = []
    for ln in lines:
        ln = ln.strip()
        if not ln:
            continue
        try:
            out.append(json.loads(ln))
        except json.JSONDecodeError:
            continue  # a torn line in the middle (crash) is skipped, never fatal
    return out, rest


def read_events(path: str | Path, kinds: Iterable[str] | None = None) -> list[dict]:
    """All complete records; a partial last line is ignored (it is still being written)."""
    p = Path(path)
    if p.is_dir():
        p = p / FILENAME
    if not p.exists():
        return []
    recs, _ = _parse_lines(p.read_text(encoding="utf-8", errors="replace"))
    ks = set(kinds) if kinds else None
    return [r for r in recs if ks is None or r.get("kind") in ks]


class EventTail:
    """Incremental tolerant reader: each `poll()` returns newly completed records."""

    def __init__(self, path: str | Path) -> None:
        p = Path(path)
        self.path = p / FILENAME if p.is_dir() else p
        self._pos = 0
        self._partial = ""

    def poll(self) -> list[dict]:
        if not self.path.exists():
            return []
        with self.path.open("rb") as f:
            f.seek(self._pos)
            chunk = f.read()
        self._pos += len(chunk)
        recs, self._partial = _parse_lines(self._partial + chunk.decode("utf-8", "replace"))
        return recs

    def wait_for(self, pred: Callable[[dict], bool], timeout_s: float,
                 interval_s: float = 0.05) -> dict | None:
        """Blocking re-poll (wall seconds) until a record satisfies `pred`."""
        import time

        deadline = time.monotonic() + timeout_s
        while True:
            for r in self.poll():
                if pred(r):
                    return r
            if time.monotonic() >= deadline:
                return None
            time.sleep(interval_s)


def track_det_ids(records: Iterable[dict]) -> dict[str, list[str]]:
    """track_id -> every det_id seen in its `track.update` records (for the C87 join)."""
    out: dict[str, list[str]] = {}
    for r in records:
        if r.get("kind") == "track.update":
            seen = out.setdefault(r["track_id"], [])
            seen.extend(d for d in r.get("det_ids", []) if d not in seen)
    return out
