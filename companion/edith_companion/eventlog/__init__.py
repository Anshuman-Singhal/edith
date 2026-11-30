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
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from edith_common.clock import ScaledClock
from edith_common.io import JsonlTail, read_jsonl
from pydantic import BaseModel

__all__ = ["EventLog", "EventTail", "read_events", "track_det_ids", "DEFAULT_TOPICS"]

FILENAME = "events.jsonl"
# Bus topics the companion logs by default (I5: every transition is in the event log).
DEFAULT_TOPICS = ("session.*", "gateway.refused", "gateway.slow_client", "glasses.input.event",
                  "glasses.voice.*", "glasses.hud.event", "voice.*", "intent.*", "proposal.*",
                  "confirmation.*", "safety.*", "asset.link", "asset.execution", "asset.mode",
                  "asset.configure", "outbound.*", "alert.*", "track.*", "feedback.*", "tak.*",
                  "ui.*", "task.error", "wiring.error", "perception.*")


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


def read_events(path: str | Path, kinds: Iterable[str] | None = None) -> list[dict]:
    """All complete records; a partial last line is ignored (it is still being written)."""
    p = Path(path)
    recs = read_jsonl(p / FILENAME if p.is_dir() else p)
    ks = set(kinds) if kinds else None
    return [r for r in recs if ks is None or r.get("kind") in ks]


class EventTail(JsonlTail):
    """Incremental tolerant reader (`edith_common.io.JsonlTail`) of a run dir or log file."""

    def __init__(self, path: str | Path) -> None:
        p = Path(path)
        super().__init__(p / FILENAME if p.is_dir() else p)


def track_det_ids(records: Iterable[dict]) -> dict[str, list[str]]:
    """track_id -> every det_id seen in its `track.update` records (for the C87 join)."""
    out: dict[str, list[str]] = {}
    for r in records:
        if r.get("kind") == "track.update":
            seen = out.setdefault(r["track_id"], [])
            seen.extend(d for d in r.get("det_ids", []) if d not in seen)
    return out
