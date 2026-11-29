"""Scope guard: `tak/` is the only CoT egress (interfaces §7).

Every outbound event passes `ScopeGuard.check` with its provenance. Refused:
- any `type`/`how` pair outside the §7 table,
- `a-h-*` (and any non-`u` affiliation on a track) without `affiliation_src=human`,
- anything describing a friend-associated track (`assoc_friend_uid` set, C52/C98),
- a track-row type from any source but `track`, except a `retract` that is already stale
  (`stale <= time`: the ATAK-CIV delete fallback re-sends the last event expired).
Each refusal is logged (logger ``edith.tak.guard``) and kept in `refusals`.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from .cot import HOW_CONTROL, CotEvent

__all__ = ["Provenance", "ScopeGuard", "ALLOWED"]

log = logging.getLogger("edith.tak.guard")

# (type regex, allowed hows) — one entry per §7 row.
ALLOWED: list[tuple[str, re.Pattern, frozenset[str]]] = [
    ("self/teammate PLI", re.compile(r"a-f-G-U-C"), frozenset({"m-g", "m-s"})),
    ("own quadcopter", re.compile(r"a-f-A-M-H-Q"), frozenset({"m-g", "m-s"})),
    ("machine track / MARK", re.compile(r"a-u-G(-E-V)?"), frozenset({"m-f", "h-e"})),
    ("human reclassify", re.compile(r"a-[hnf]-G(-E-V)?"), frozenset({"h-e"})),
    ("camera SPI", re.compile(r"b-m-p-s-p-i"), frozenset({"m-g"})),
    ("NAI / checkpoint", re.compile(r"b-m-p-w"), frozenset({"h-e"})),
    ("delete", re.compile(r"t-x-d-d"), frozenset({HOW_CONTROL})),
    ("ping / pong", re.compile(r"t-x-c-t(-r)?"), frozenset({HOW_CONTROL})),
]


@dataclass(frozen=True)
class Provenance:
    """Where an outbound event came from. `kind` is
    self|asset|spi|point|track|delete|retract|ping."""

    kind: str
    affiliation_src: str | None = None    # tracks: machine|human
    assoc_friend_uid: str | None = None   # tracks: set ⇒ never published
    track_id: str | None = None
    dismissed: bool = False               # tracks: operator-dismissed when emitted


class ScopeGuard:
    def __init__(self) -> None:
        self.refusals: list[dict] = []

    def refuse(self, ev: CotEvent, prov: Provenance, reason: str) -> str:
        rec = {"uid": ev.uid, "type": ev.type, "how": ev.how, "kind": prov.kind,
               "track_id": prov.track_id, "reason": reason}
        self.refusals.append(rec)
        log.warning("CoT refused: %s (uid=%s type=%s how=%s)", reason, ev.uid, ev.type, ev.how)
        return reason

    def check(self, ev: CotEvent, prov: Provenance) -> str | None:
        """None if `ev` may leave; otherwise the refusal reason (already logged)."""
        row = next((name for name, rx, hows in ALLOWED
                    if rx.fullmatch(ev.type) and ev.how in hows), None)
        if row is None:
            return self.refuse(ev, prov, "type/how outside the §7 table")
        if ev.type.startswith("a-h") and prov.affiliation_src != "human":
            return self.refuse(ev, prov, "a-h-* without affiliation_src=human (I6)")
        if prov.kind == "track":
            # a delete of a track published before its association is allowed (kind "delete")
            if prov.assoc_friend_uid:
                return self.refuse(ev, prov, "friend-associated track (C52)")
            if ev.type[2] != "u" and prov.affiliation_src != "human":
                return self.refuse(ev, prov, "non-unknown affiliation from a machine source (I6)")
        elif row in ("machine track / MARK", "human reclassify") and not (
                prov.kind == "retract" and ev.stale_ms <= ev.time_ms):
            return self.refuse(ev, prov, f"track type from a {prov.kind!r} source")
        return None
