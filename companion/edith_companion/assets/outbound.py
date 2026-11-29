"""Outbound MAVLink classifier and gate (interfaces §6, C50, I1, I2, I7).

Every message the `AssetAdapter` emits passes `OutboundGate.check(msg, proposal_id)` before it
reaches the socket. `classify(msg)` maps it to MOTION, SAFE or CONFIG; anything else is
dropped and logged as `outbound.blocked`.

| Class | Messages | Rule |
|---|---|---|
| MOTION | `COMMAND_*` 400 arm/disarm, 22 takeoff, 192 reposition, 34 orbit, 300 mission start, 20 RTL, 21 land, 178 speed, 176 set-mode ≠ AUTO.LOITER; `MISSION_COUNT`/`MISSION_ITEM_INT`/`MISSION_CLEAR_ALL` of mission type (or type ALL for clear) | a DISPATCHED proposal for this asset with a Confirmation later than the last SafetyStop on it |
| SAFE | 176 set-mode AUTO.LOITER (the hold) and its retries | always, except never for a `lost` link (holds are never queued) |
| CONFIG | `HEARTBEAT`, `SET_MESSAGE_INTERVAL` (msg or cmd 511) | any time |
| CONFIG | `PARAM_SET`, `PARAM_REQUEST_READ`, fence-type `MISSION_COUNT`/`MISSION_ITEM_INT`/`MISSION_CLEAR_ALL` and the fence read-back `MISSION_REQUEST_LIST`/`MISSION_REQUEST_INT`/`MISSION_ACK` | only while known disarmed |
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from edith_companion.assets.px4 import E, M, px4_classify

__all__ = ["MOTION", "SAFE", "CONFIG", "classify", "OutboundGate", "Decision", "MotionAuth",
           "COMMAND_CLASS", "MESSAGE_CLASS"]

log = logging.getLogger("edith.outbound")

MOTION, SAFE, CONFIG = "MOTION", "SAFE", "CONFIG"

# COMMAND_INT / COMMAND_LONG command id -> class (176 is resolved by its target mode).
COMMAND_CLASS: dict[int, str] = {
    E.CMD_COMPONENT_ARM_DISARM: MOTION,
    E.CMD_NAV_TAKEOFF: MOTION,
    E.CMD_DO_REPOSITION: MOTION,
    E.CMD_DO_ORBIT: MOTION,
    E.CMD_MISSION_START: MOTION,
    E.CMD_NAV_RETURN_TO_LAUNCH: MOTION,
    E.CMD_NAV_LAND: MOTION,
    E.CMD_DO_CHANGE_SPEED: MOTION,
    E.CMD_DO_SET_MODE: MOTION,  # SAFE iff the target is AUTO.LOITER
    E.CMD_SET_MESSAGE_INTERVAL: CONFIG,
}
_MISSION_WRITE = frozenset({"MISSION_COUNT", "MISSION_ITEM_INT", "MISSION_CLEAR_ALL"})
_FENCE_READ = frozenset({"MISSION_REQUEST_LIST", "MISSION_REQUEST_INT", "MISSION_ACK"})
# Non-command message types -> class (mission-typed ones are resolved below).
MESSAGE_CLASS: dict[str, str] = {
    "HEARTBEAT": CONFIG, "SET_MESSAGE_INTERVAL": CONFIG,
    "PARAM_SET": CONFIG, "PARAM_REQUEST_READ": CONFIG,
}
_ANY_TIME = frozenset({"HEARTBEAT", "SET_MESSAGE_INTERVAL"})


def _is_hold(msg) -> bool:
    return M.encode_mode(int(msg.param2), int(msg.param3)) == M.AUTO_LOITER


def classify(msg) -> str | None:
    """MOTION | SAFE | CONFIG, or None (not allowed to leave the companion).

    The table is WS-D's `edith_common.px4.classify` (shared with the linkshaper wire log); the
    companion adds the fence read-back messages (CONFIG), which the shared table leaves out.
    """
    cls = px4_classify(msg)
    if cls is not None:
        return cls
    if msg.get_type() in _FENCE_READ:
        return CONFIG if int(getattr(msg, "mission_type", 0)) == E.MISSION_TYPE_FENCE else None
    return None


def _anytime_config(msg) -> bool:
    t = msg.get_type()
    if t in _ANY_TIME:
        return True
    return t in ("COMMAND_INT", "COMMAND_LONG") and int(msg.command) == E.CMD_SET_MESSAGE_INTERVAL


@dataclass(frozen=True)
class MotionAuth:
    """A DISPATCHED proposal with its valid Confirmation (from the safety core)."""
    proposal_id: str
    confirmation_ts_ms: int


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
    last_stop_ms: int | None = None
    auths: dict[str, MotionAuth] = field(default_factory=dict)
    blocked: list[dict] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=lambda: {MOTION: 0, SAFE: 0, CONFIG: 0})
    # The safety core's `authorize_motion(asset_id, proposal_id)`; when set it is the sole
    # MOTION authority (asked before EVERY MOTION send, I1/I7). Without it (standalone/tests)
    # the gate uses its own dispatch()/note_stop() record.
    authorizer: Any = None

    # ---- authority (fed by the safety core via AssetAdapter.dispatch / hold)
    def dispatch(self, proposal_id: str, confirmation_ts_ms: int) -> None:
        self.auths[proposal_id] = MotionAuth(proposal_id, int(confirmation_ts_ms))

    def revoke(self, proposal_id: str | None = None) -> None:
        if proposal_id is None:
            self.auths.clear()
        else:
            self.auths.pop(proposal_id, None)

    def note_stop(self, ts_ms: int) -> None:
        """A SafetyStop at ts_ms scoped to this asset (I7): older authorities die."""
        self.last_stop_ms = max(self.last_stop_ms or 0, int(ts_ms))
        self.auths = {k: a for k, a in self.auths.items()
                      if a.confirmation_ts_ms > self.last_stop_ms}

    # ---- the gate
    def check(self, msg, proposal_id: str | None = None) -> Decision:
        cls = classify(msg)
        if cls is None:
            return self._block(msg, None, "unlisted message")
        if cls == MOTION and self.authorizer is not None:
            if not proposal_id or not self.authorizer(self.asset_id, proposal_id):
                return self._block(msg, cls, "safety core did not authorize this MOTION")
        elif cls == MOTION:
            auth = self.auths.get(proposal_id) if proposal_id else None
            if auth is None:
                return self._block(msg, cls, "MOTION without a dispatched, confirmed proposal")
            if self.last_stop_ms is not None and auth.confirmation_ts_ms <= self.last_stop_ms:
                return self._block(msg, cls, "confirmation predates the last SafetyStop (I7)")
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
