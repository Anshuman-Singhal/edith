"""Small file readers shared by every package: a tolerant JSONL reader and tail, the event-log
record body, and the YAML 1.2-style loader the scenario files need."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from pathlib import Path

import yaml

__all__ = ["JsonlTail", "body", "load_yaml", "parse_jsonl", "read_jsonl"]


def parse_jsonl(data: bytes) -> tuple[list[dict], bytes]:
    """Complete lines -> records, plus the trailing partial line (still bytes, so a multi-byte
    character split across two reads is decoded whole). A torn line is skipped, never fatal."""
    *lines, rest = data.split(b"\n")
    out: list[dict] = []
    for ln in lines:
        if not ln.strip():
            continue
        try:
            out.append(json.loads(ln.decode("utf-8", "replace")))
        except json.JSONDecodeError:
            continue
    return out, rest


def read_jsonl(path: str | Path, complete_only: bool = True) -> list[dict]:
    """Every record in `path` ([] if missing). The partial last line is ignored (a writer may
    be mid-line) unless `complete_only=False`, when it is parsed if it is whole JSON."""
    p = Path(path)
    if not p.exists():
        return []
    recs, rest = parse_jsonl(p.read_bytes())
    if not complete_only and rest.strip():
        recs += parse_jsonl(rest + b"\n")[0]
    return recs


class JsonlTail:
    """Incremental tolerant reader: each `poll()` returns the records completed since the last
    poll."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._pos = 0
        self._partial = b""

    def poll(self) -> list[dict]:
        try:
            with self.path.open("rb") as f:
                f.seek(self._pos)
                chunk = f.read()
        except FileNotFoundError:
            return []
        self._pos += len(chunk)
        recs, self._partial = parse_jsonl(self._partial + chunk)
        return recs

    def wait_for(self, pred: Callable[[dict], bool], timeout_s: float,
                 interval_s: float = 0.05) -> dict | None:
        """Blocking re-poll (wall seconds) until a record satisfies `pred`."""
        deadline = time.monotonic() + timeout_s
        while True:
            for r in self.poll():
                if pred(r):
                    return r
            if time.monotonic() >= deadline:
                return None
            time.sleep(interval_s)


def body(rec: dict) -> dict:
    """An event-log record's payload: `rec["body"]` when it is a dict, else the flat record
    (`alert.created` and `track.update` are written flat)."""
    b = rec.get("body", rec)
    return b if isinstance(b, dict) else rec


class _Loader(yaml.SafeLoader):
    """YAML 1.2-style booleans: only true/false. Scenario keys use `on:` and `video: off`,
    which YAML 1.1 would turn into booleans."""


_Loader.yaml_implicit_resolvers = {
    k: [(tag, rx) for tag, rx in v if tag != "tag:yaml.org,2002:bool"]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"))


def load_yaml(text: str):
    """`yaml.safe_load` with YAML 1.2 booleans (`on`/`off`/`yes`/`no` stay strings)."""
    return yaml.load(text, Loader=_Loader)  # noqa: S506 - SafeLoader subclass
