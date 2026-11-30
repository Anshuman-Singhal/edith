"""Outbound MAVLink classifier and gate (interfaces §6, C50, I1, I2, I7).

Every message the `AssetAdapter` emits passes `OutboundGate.check(msg, proposal_id)` before it
reaches the socket. `classify(msg)` maps it to MOTION, SAFE or CONFIG; anything else is
dropped and logged as `outbound.blocked`.

| Class | Messages | Rule |
|---|---|---|
| MOTION | `COMMAND_*` 400 arm/disarm, 22 takeoff, 192 reposition, 34 orbit, 300 mission start, 20 RTL, 21 land, 178 speed, 176 set-mode ≠ AUTO.LOITER; `MISSION_COUNT`/`MISSION_ITEM_INT`/`MISSION_CLEAR_ALL` of mission type (or type ALL for clear) | `authorizer(asset_id, proposal_id)` is True: the safety core's `authorize_motion` (a DISPATCHED proposal for this asset with a Confirmation later than the last SafetyStop on it, I1/I7). No authorizer: every MOTION is blocked (fail closed) |
| SAFE | 176 set-mode AUTO.LOITER (the hold) and its retries | always, except never for a `lost` link (holds are never queued) |
| CONFIG | `HEARTBEAT`, `SET_MESSAGE_INTERVAL` (msg or cmd 511) | any time |
| CONFIG | `PARAM_SET`, `PARAM_REQUEST_READ`, fence-type `MISSION_COUNT`/`MISSION_ITEM_INT`/`MISSION_CLEAR_ALL` and the fence read-back `MISSION_REQUEST_LIST`/`MISSION_REQUEST_INT`/`MISSION_ACK` | only while known disarmed |
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from edith_companion.assets.px4 import E, px4_classify

__all__ = ["MOTION", "SAFE", "CONFIG", "classify", "OutboundGate", "Decision"]

log = logging.getLogger("edith.outbound")

MOTION, SAFE, CONFIG = "MOTION", "SAFE", "CONFIG"
_ANY_TIME = frozenset({"HEARTBEAT", "SET_MESSAGE_INTERVAL"})


def classify(msg) -> str | None:
    """MOTION | SAFE | CONFIG, or None (not allowed to leave the companion). The table is
    `edith_common.px4.classify`, the single table shared with the linkshaper wire log."""
    return px4_classify(msg)


def _anytime_config(msg) -> bool:
    t = msg.get_type()
    if t in _ANY_TIME:
        return True
    return t in ("COMMAND_INT", "COMMAND_LONG") and int(msg.command) == E.CMD_SET_MESSAGE_INTERVAL


@dataclass(frozen=True)
class Decision:
    allowed: bool
    cls: str | None
    reason: str = ""


@dataclass
class OutboundGate:
    asset_id: str
    bus: Any = None
    armed: bool | None = None  # None = not heard yet (treated as armed for CONFIG params)
    link_state: str = "ok"
    blocked: list[dict] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=lambda: {MOTION: 0, SAFE: 0, CONFIG: 0})
    # The one MOTION authority: the safety core's `authorize_motion(asset_id, proposal_id)`,
    # asked before EVERY MOTION send (I1/I7). None (no safety core): MOTION is never sent.
    authorizer: Any = None

    # ---- the gate
    def check(self, msg, proposal_id: str | None = None) -> Decision:
        cls = classify(msg)
        if cls is None:
            return self._block(msg, None, "unlisted message")
        if cls == MOTION:
            if self.authorizer is None:
                return self._block(msg, cls, "no MOTION authority (no safety core)")
            if not proposal_id or not self.authorizer(self.asset_id, proposal_id):
                return self._block(msg, cls, "safety core did not authorize this MOTION")
        elif cls == SAFE:
            if self.link_state == "lost":
                return self._block(msg, cls, "link lost: hold not sent, never queued")
        elif not _anytime_config(msg) and self.armed is not False:
            why = "armed" if self.armed else "armed state unknown"
            return self._block(msg, cls, f"params/fence only while disarmed ({why})")
        self.counts[cls] += 1
        return Decision(True, cls)

    def _block(self, msg, cls: str | None, reason: str) -> Decision:
        rec = {"asset_id": self.asset_id, "msg_type": msg.get_type(),
               "msgid": msg.get_msgId(), "command": getattr(msg, "command", None),
               "cls": cls, "reason": reason}
        self.blocked.append(rec)
        log.warning("outbound.blocked %s", rec)
        if self.bus is not None:
            self.bus.publish("outbound.blocked", rec)
        return Decision(False, cls, reason)
