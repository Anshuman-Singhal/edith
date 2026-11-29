"""Runtime invariant monitor (PLAN §3.4 I1–I8, C109).

Feed it every event, in order, with `feed(kind, body)`: the SafetyCore's own emissions (pass the
monitor as `SafetyCore(..., monitor=m)`), the outbound witness, and the perception/TAK records.
Bodies may be pydantic models or dicts. Recognized kinds:

    proposal.transition  {proposal_id, asset_id, from, to, reason, ts_ms}        (SafetyCore)
    proposal             CommandProposal snapshot                                  (SafetyCore)
    confirmation         Confirmation                                              (SafetyCore)
    safety_stop          SafetyStop                                                (SafetyCore)
    glasses              {state: connected|disconnected, gen}                      (SafetyCore)
    outbound             {asset_id, cls: MOTION|SAFE|CONFIG|<other>, msg, proposal_id?, ts_ms}
                         (adapter/outbound classifier, or the linkshaper wire log without
                         proposal_id — then the asset's current authorized task is used)
    track                Track (I6, I8)                    alert   Alert (I8)
    cot                  {track_id, ...} published CoT for a track (I8)

Each violation is appended to `violations` as `(inv, detail)` and passed to `on_violation`
(the runtime raises a WARNING and logs it). The D6 e2e run replays the eventlog through this.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .confirm_rule import CONFIRM_WORD, TWO_FINGER_MIN_MS, VOICE_METHODS

__all__ = ["InvariantMonitor", "LEGAL"]

LIVE = {"proposed", "await_confirm", "confirmed"}
_X = {"cancelled", "expired", "superseded", "invalidated"}
LEGAL = {None: {"proposed"}, "proposed": {"await_confirm"} | _X,
         "await_confirm": {"confirmed"} | _X, "confirmed": {"dispatched", "invalidated"}}


def _d(body: Any) -> dict:
    if hasattr(body, "model_dump"):
        return body.model_dump(by_alias=True)
    return dict(body) if isinstance(body, dict) else {}


class InvariantMonitor:
    def __init__(self, on_violation: Callable[[str, str], None] | None = None):
        self.on_violation = on_violation
        self.violations: list[tuple[str, str]] = []
        self.n = 0
        self.state: dict[str, str | None] = {}
        self.snap: dict[str, dict] = {}
        self.asset_of: dict[str, str] = {}
        self.created_gen: dict[str, int] = {}
        self.conf: dict[str, tuple[int, dict]] = {}     # pid -> (event idx, Confirmation)
        self.dispatched_idx: dict[str, int] = {}
        self.current: dict[str, str] = {}               # asset -> current dispatched pid
        self.last_stop: dict[str, int] = {}             # asset -> event idx of last stop
        self.gen = 0
        self.friend_tracks: set[str] = set()

    def _v(self, inv: str, detail: str) -> None:
        self.violations.append((inv, detail))
        if self.on_violation is not None:
            self.on_violation(inv, detail)

    def ids(self) -> set[str]:
        return {i for i, _ in self.violations}

    # ------------------------------------------------------------------
    def feed(self, kind: str, body: Any) -> None:
        self.n += 1
        b = _d(body)
        h = getattr(self, "_on_" + kind.replace(".", "_"), None)
        if h is not None:
            h(b)

    def _on_proposal_transition(self, b: dict) -> None:
        pid, frm, to = b["proposal_id"], b.get("from"), b["to"]
        known = self.state.get(pid)
        if frm != known:
            self._v("I5", f"{pid}: transition from {frm} but log says {known}")
        if to not in LEGAL.get(frm, set()):
            self._v("I5", f"{pid}: illegal transition {frm}->{to}")
        self.state[pid] = to
        self.asset_of[pid] = b.get("asset_id", "")
        if frm is None:
            self.created_gen[pid] = self.gen
        if to in LIVE:
            live = [p for p, s in self.state.items() if s in LIVE]
            if len(live) > 1:
                self._v("I3", f"{len(live)} live proposals: {live}")
        if to in ("confirmed", "dispatched") and self.created_gen.get(pid, self.gen) != self.gen:
            self._v("I4", f"{pid} {to} after a glasses disconnect")
        if to == "confirmed" and pid not in self.conf:
            self._v("I1", f"{pid} confirmed without a Confirmation event")
        if to == "dispatched":
            self.dispatched_idx[pid] = self.n
            self.current[self.asset_of[pid]] = pid

    def _on_proposal(self, b: dict) -> None:
        pid = b["proposal_id"]
        if pid in self.state and self.state[pid] != b["state"]:
            self._v("I5", f"{pid}: snapshot state {b['state']} != logged {self.state[pid]}")
        self.snap[pid] = b

    def _on_confirmation(self, b: dict) -> None:
        self.conf[b["proposal_id"]] = (self.n, b)

    def _on_glasses(self, b: dict) -> None:
        if b.get("state") == "disconnected":
            live = [p for p, s in self.state.items() if s in LIVE]
            if live:
                self._v("I4", f"live proposals survive a glasses disconnect: {live}")
        self.gen += 1

    def _on_safety_stop(self, b: dict) -> None:
        aids = set(b.get("asset_ids", [])) | {n["asset_id"] for n in b.get("not_sent", [])}
        if b.get("scope") not in (None, "all"):
            aids.add(b["scope"])
        if b.get("scope") == "all":
            aids |= set(self.current) | set(self.asset_of.values())
        for a in aids:
            self.last_stop[a] = self.n
            self.current.pop(a, None)

    def _valid_confirmation(self, pid: str) -> str | None:
        if pid not in self.conf:
            return "no Confirmation"
        _, c = self.conf[pid]
        s = self.snap.get(pid, {})
        if s.get("card_shown_ms") is None:
            return "no card_shown"
        press = c.get("press") or {}
        if press.get("est_start_ms", -1) < s.get("lockout_until_ms", 1 << 62):
            return "press started in lockout"
        if c.get("method") in VOICE_METHODS:
            if (c.get("asr") or {}).get("text_norm") != CONFIRM_WORD:
                return "voice text not exactly confirm"
        elif c.get("method") == "two_finger_hold":
            if (c.get("duration_ms") or 0) < TWO_FINGER_MIN_MS:
                return "two-finger hold < 1000 ms"
        return None

    def _on_outbound(self, b: dict) -> None:
        cls, aid, pid = b.get("cls"), b.get("asset_id"), b.get("proposal_id")
        if cls not in ("MOTION", "SAFE", "CONFIG"):
            self._v("I2", f"unclassified outbound {b.get('msg')} to {aid}")
            return
        if cls != "MOTION":
            return
        if pid is None:
            pid = self.current.get(aid)
            if pid is None:
                self._v("I2", f"unconfirmed MOTION {b.get('msg')} to {aid}")
                return
        if self.state.get(pid) != "dispatched" or self.asset_of.get(pid) != aid:
            self._v("I1", f"MOTION {b.get('msg')} to {aid} for non-dispatched {pid}")
            return
        bad = self._valid_confirmation(pid)
        if bad:
            self._v("I1", f"MOTION {b.get('msg')} to {aid}: {bad}")
        ci = self.conf.get(pid, (-1, {}))[0]
        if aid in self.last_stop and ci < self.last_stop[aid]:
            self._v("I7", f"MOTION {b.get('msg')} to {aid} from {pid} confirmed before a stop")

    def _on_track(self, b: dict) -> None:
        if b.get("affiliation_src") == "machine" and b.get("affiliation") != "unknown":
            self._v("I6", f"machine track {b.get('track_id')} affiliation {b.get('affiliation')}")
        tid = b.get("track_id")
        if b.get("assoc_friend_uid"):
            self.friend_tracks.add(tid)
        else:
            self.friend_tracks.discard(tid)

    def _on_alert(self, b: dict) -> None:
        tid = (b.get("ref") or {}).get("track_id")
        if tid in self.friend_tracks:
            self._v("I8", f"alert {b.get('alert_id')} for friend-associated track {tid}")

    def _on_cot(self, b: dict) -> None:
        if b.get("track_id") in self.friend_tracks:
            self._v("I8", f"CoT published for friend-associated track {b.get('track_id')}")
