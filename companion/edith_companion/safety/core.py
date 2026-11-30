"""SafetyCore: gate, proposal FSM, presses, safety stop, task dispatch (PLAN §3.4).

Synchronous and deterministic: every entry point first runs `_poll()` (timers: lockout end,
expiry, double-tap hold, gesture-dismiss undo, composed-task altitude waits) against
`clock.now_ms()`, then handles its input. Stops are the exception: a triple-tap or a spoken stop
is handled *before* `_poll()`, and `stop()` isolates every asset, so no timer, adapter or
state-machine error can delay or block a hold (review SAF-2, SAF-12). The runtime calls
`tick()` periodically (≥10 Hz). See `edith_companion.safety` for the public API summary.
"""

from __future__ import annotations

import dataclasses
import logging
import secrets
import uuid
from dataclasses import dataclass, field
from typing import Any

from edith_common.models import (
    CommandIntent,
    CommandProposal,
    ConfirmAsr,
    Confirmation,
    Execution,
    Feedback,
    HudEvent,
    InputEvent,
    NotSent,
    Press,
    ResolvedTarget,
    SafetyStop,
    VoiceSessionStart,
    VoiceSessionStop,
    VoiceText,
)

from . import confirm_rule as cr
from . import gate as gate_mod
from .gate import GateConfig
from .ports import AssetPort, Clock, Draft, Emit, Resolver, WorldView

__all__ = ["SafetyCore", "SafetyConfig", "LIVE_STATES", "TERMINAL_STATES", "TRANSITIONS",
           "PANEL_CONFIRM_HINT"]

log = logging.getLogger("edith.safety")

LIVE_STATES = frozenset({"proposed", "await_confirm", "confirmed"})
TERMINAL_STATES = frozenset({"dispatched", "cancelled", "expired", "superseded", "invalidated"})
_EXITS = {"cancelled", "expired", "superseded", "invalidated"}
TRANSITIONS: dict[str, frozenset[str]] = {
    "proposed": frozenset({"await_confirm"} | _EXITS),
    "await_confirm": frozenset({"confirmed"} | _EXITS),
    "confirmed": frozenset({"dispatched", "invalidated"}),
}
BARE = ("watch", "mark", "dismiss", "details", "say again", "say_again")
TAPS = ("tap", "double_tap", "triple_tap")
SETTLED = {"dispatched": "sent", "expired": "not_sent_timeout", "cancelled": "cancelled"}
SETTLE_MS = 2_000          # a settled card (acked, no_ack, timeout, cancelled) stays this long
NO_ACK_MS = 3_000          # `sent` with no ACK this long becomes `no_ack` (hud §6)
PANEL_CONFIRM_HINT = "TYPED CONFIRM REFUSED · CONFIRM ON THE GLASSES, OR /TOUCH"   # L29


@dataclass(frozen=True)
class SafetyConfig:
    operator_id: str = "op-1"
    lockout_ms: int = cr.LOCKOUT_MS
    expiry_ms: int = cr.EXPIRY_MS
    final_grace_ms: int = cr.FINAL_GRACE_MS
    temple_enabled: bool = False              # set after T7 passes with 0 false triggers
    touch_companion_enabled: bool = True
    double_tap_hold_ms: int = 400             # C47
    undo_ms: int = 3_000                      # gesture dismiss undo window (C47)
    toast_ms: int = 3_000
    takeoff_alt_frac: float = 0.9             # composed task: verb once alt >= 0.9 * target
    gate: GateConfig = field(default_factory=GateConfig)
    asr_conf_min: float | None = None
    require_closed_grammar: bool = False
    voice_snr_min_db: float | None = cr.VOICE_SNR_MIN_DB    # L28 noise gate (None: off)


@dataclass
class _Prop:
    f: dict[str, Any]
    draft: Draft
    created_gen: int
    card_shown_gen: int | None = None
    confirmation: Confirmation | None = None

    @property
    def id(self) -> str:
        return self.f["proposal_id"]

    @property
    def state(self) -> str:
        return self.f["state"]


@dataclass
class _Press:
    kind: str                       # ptt | bt_ptt | two_finger_hold | touch_companion
    method: str                     # ptt | bt_ptt | text | two_finger_hold | touch_companion
    t_recv_ms: int
    held_ms: int
    est_start_ms: int
    ctx_proposal_id: str | None
    gen: int | None
    end_recv_ms: int | None = None
    session_id: str | None = None
    lines: list[str] = field(default_factory=list)
    final_recv_ms: int | None = None
    asr_conf: float | None = None
    pending_confirm: CommandIntent | None = None
    duration_ms: int | None = None
    snr_db: float | None = None     # L28: lowest press SNR estimate reported with its lines


@dataclass
class _Task:
    proposal_id: str
    asset_id: str
    actions: list[tuple]
    confirm_seq: int
    cancelled: bool = False
    acked: bool = False


class SafetyCore:
    def __init__(self, adapter: AssetPort, clock: Clock, emit: Emit, *,
                 world: WorldView, resolver: Resolver | None = None,
                 config: SafetyConfig | None = None, monitor=None):
        self.adapter = adapter
        self.clock = clock
        self._emit_cb = emit
        self.world = world
        self.resolver = resolver
        self.cfg = config or SafetyConfig()
        self.monitor = monitor
        self._rule_cfg = cr.RuleConfig(temple_enabled=self.cfg.temple_enabled,
                                       asr_conf_min=self.cfg.asr_conf_min,
                                       require_closed_grammar=self.cfg.require_closed_grammar,
                                       voice_snr_min_db=self.cfg.voice_snr_min_db)
        self.rtt_ms: float = 0.0
        self.proposals: dict[str, _Prop] = {}
        self._live: str | None = None
        self.gen = 0
        self.connected = True
        self.active_session: str | None = None     # gateway session id of the active glasses
        self._open: dict[str, _Press] = {}         # "ptt" | "bt_ptt" -> open press
        self._sessions: dict[str, _Press] = {}
        self._tasks: dict[str, _Task] = {}
        self._seq = 0                              # event counter (ordering for I7)
        self._stop_seq: dict[str, int] = {}
        self.displayed_alert: str | None = None
        self.pinned_alert: str | None = None
        self._tap_count: dict[tuple[str, int], int] = {}      # (session, gesture_seq) -> taps
        self._stopped_seqs: set[tuple[str, int]] = set()
        self._pending_double: tuple[int, int] | None = None     # (gesture_seq, due_ms)
        self._pending_dismiss: tuple[str, int] | None = None    # (alert_id, due_ms)
        # The card after it stops being confirmable (RUN-7): [pid, hud state, since_ms]
        self._settled: list | None = None

    # ------------------------------------------------------------------ helpers
    def _now(self) -> int:
        return int(self.clock.now_ms())

    def _emit(self, kind: str, payload: Any) -> None:
        self._seq += 1
        if self.monitor is not None:
            self.monitor.feed(kind, payload)
        self._emit_cb(kind, payload)

    def toast(self, text: str, tier: str = "advisory", until_in_ms: int | None = None) -> None:
        """A HUD toast. A WARNING toast holds the banner and the glasses hide an open card
        under it, so it also invalidates the live card (C47, glasses R2-8): a confirm can never
        land on a card the operator cannot see."""
        self._emit("toast", {"text": text, "tier": tier,
                             "until_in_ms": self.cfg.toast_ms if until_in_ms is None
                             else int(until_in_ms)})
        if tier == "warning":
            p = self.live
            if p is not None and p.state != "confirmed":   # a dispatch in progress is not a card
                self._transition(p, "invalidated", f"warning: {text}"[:80])

    _toast = toast

    def _outcome(self, session_id: str | None, outcome: str, detail: str = "") -> None:
        self._emit("voice.outcome", {"session_id": session_id, "outcome": outcome,
                                     "detail": detail, "ts_ms": self._now()})

    def _model(self, p: _Prop) -> CommandProposal:
        return CommandProposal(**p.f)

    def _transition(self, p: _Prop, to: str, reason: str = "") -> None:
        frm = p.state
        if to not in TRANSITIONS.get(frm, ()):
            raise RuntimeError(f"illegal proposal transition {frm} -> {to}")
        p.f["state"] = to
        if to not in LIVE_STATES and self._live == p.id:
            self._live = None
            hud = SETTLED.get(to)
            self._settled = [p.id, hud, self._now()] if hud else None
        self._emit("proposal.transition", {"proposal_id": p.id, "asset_id": p.f["asset_id"],
                                           "from": frm, "to": to, "reason": reason,
                                           "ts_ms": self._now()})
        self._emit("proposal", self._model(p))

    @property
    def live(self) -> _Prop | None:
        return self.proposals.get(self._live) if self._live else None

    def live_proposal(self) -> CommandProposal | None:
        p = self.live
        return self._model(p) if p else None

    def _chip(self, asset_id: str) -> str:
        a = self.world.asset(asset_id)
        return a.chip if a is not None else asset_id

    # ------------------------------------------------------------------ timers
    def tick(self) -> None:
        self._poll()

    def _poll(self) -> None:
        """Timers. Each part is isolated: one failing part is logged and never stops the others
        or the caller's input (a stop, a disconnect)."""
        now = self._now()
        for part in (self._poll_card, self._poll_gestures, self._poll_tasks):
            try:
                part(now)
            except Exception:  # noqa: BLE001 - the timers never wedge the core (SAF-2)
                log.exception("safety timer %s failed", part.__name__)
                self._emit("error", {"where": part.__name__, "ts_ms": now})

    def _poll_card(self, now: int) -> None:
        p = self.live
        if p is None:
            return
        if p.state == "proposed" and p.f.get("card_shown_ms") is not None \
                and now >= p.f["lockout_until_ms"]:
            self._transition(p, "await_confirm", "lockout ended")
        if p.state == "confirmed":                       # dispatch is in progress, not a card
            return
        if now > p.f["expires_ms"] and not self._grace_pending(p, now):
            self._transition(p, "expired", "ptt_up not received in time")
            self._toast("NOT SENT — timed out", "caution")
            return
        a = self.world.asset(p.f["asset_id"])
        if a is None or a.link.state == "lost":
            self._transition(p, "invalidated", "asset link lost")
            self._toast(f"{self._chip(p.f['asset_id'])} LINK LOST · NOT SENT", "caution")

    def _poll_gestures(self, now: int) -> None:
        if self._pending_double and now >= self._pending_double[1]:
            self._pending_double = None
            self._do_double_tap()
        if self._pending_dismiss and now >= self._pending_dismiss[1]:
            aid, _ = self._pending_dismiss
            self._pending_dismiss = None
            self._feedback("dismiss", aid, "gesture")

    def _poll_tasks(self, now: int) -> None:
        for t in list(self._tasks.values()):
            if not t.cancelled and t.actions:
                self._run_task_safe(t)
        st = self._settled
        if st is not None:
            if st[1] == "sent" and now - st[2] >= NO_ACK_MS:
                st[1], st[2] = "no_ack", now
            elif st[1] != "sent" and now - st[2] >= SETTLE_MS:
                self._settled = None
        if self._sessions:                               # forget finished presses
            for sid, pr in list(self._sessions.items()):
                if pr.end_recv_ms is not None and pr.pending_confirm is None and (
                        pr.final_recv_ms is not None
                        or now - pr.end_recv_ms > self.cfg.final_grace_ms):
                    del self._sessions[sid]

    def _grace_pending(self, p: _Prop, now: int) -> bool:
        """A press for this card ended in time and its ASR final may still arrive (C109)."""
        for pr in self._sessions.values():
            if pr.ctx_proposal_id == p.id and pr.end_recv_ms is not None \
                    and pr.end_recv_ms <= p.f["expires_ms"] and pr.final_recv_ms is None \
                    and now <= pr.end_recv_ms + self.cfg.final_grace_ms:
                return True
        return False

    # ------------------------------------------------------------------ glasses session
    def on_glasses_connect(self, session_id: str | None = None) -> None:
        """A glasses session opened (or was promoted): it becomes the active one, the single
        source of truth for which session may confirm or command (SAF-5, L33). The previous
        session's card dies with it (I4). Stops come from any session (`on_input`, L33)."""
        self._poll()
        if self.connected:
            self._drop_glasses("glasses session replaced")
        self.gen += 1
        self.connected = True
        self.active_session = session_id
        self._emit("glasses", {"state": "connected", "gen": self.gen, "session_id": session_id,
                               "ts_ms": self._now()})

    def on_glasses_disconnect(self, session_id: str | None = None) -> None:
        """A glasses session closed. Ignored unless it is the active session (a stale socket
        that closes after the glasses reconnected must not disable the live one, SAF-5)."""
        if session_id is not None and session_id != self.active_session:
            return
        self._poll()
        if not self.connected:
            return
        self._drop_glasses("glasses drop")
        self.connected = False
        self.active_session = None
        self._emit("glasses", {"state": "disconnected", "gen": self.gen, "session_id": session_id,
                               "ts_ms": self._now()})

    def _drop_glasses(self, reason: str) -> None:
        p = self.live
        if p is not None:
            self._transition(p, "invalidated", reason)     # I4: no command survives
        self._open.clear()
        self._sessions.clear()
        self._pending_double = None
        self._tap_count.clear()                            # gesture_seq restarts per session
        self._stopped_seqs.clear()                         # (SAF-1)
        self.displayed_alert = None
        self.gen += 1

    def on_rtt(self, rtt_ms: float) -> None:
        self.rtt_ms = max(0.0, float(rtt_ms))

    # ------------------------------------------------------------------ hud events
    def on_hud_event(self, ev: HudEvent) -> None:
        self._poll()
        if not self.connected:
            return
        now = self._now()
        p = self.live
        if ev.kind == "card_shown":
            if p is not None and ev.ref == p.id and p.f.get("card_shown_ms") is None:
                p.card_shown_gen = self.gen
                p.f["card_shown_ms"] = now
                p.f["lockout_until_ms"] = now + self.cfg.lockout_ms
                p.f["expires_ms"] = now + self.cfg.expiry_ms
                self._emit("proposal", self._model(p))
        elif ev.kind == "card_cleared":
            if p is not None and ev.ref == p.id and p.f.get("card_shown_ms") is not None:
                self._transition(p, "invalidated", "card cleared on glasses")
        elif ev.kind == "alert_shown":
            self.displayed_alert = ev.ref
        elif ev.kind == "alert_cleared":
            if self.displayed_alert == ev.ref:
                self.displayed_alert = None
        elif ev.kind == "inset_close":
            self.pinned_alert = None

    def on_warning(self, alert_id: str | None = None) -> None:
        """A WARNING alert was raised: it invalidates the card (C47)."""
        self._poll()
        p = self.live
        if p is not None:
            self._transition(p, "invalidated", f"warning {alert_id or ''}".strip())

    # ------------------------------------------------------------------ inputs
    def is_active(self, session_id: str | None) -> bool:
        """`None` (in-process callers and tests) means the active session."""
        return session_id is None or session_id == self.active_session

    def on_input(self, ev: InputEvent, t_recv_ms: int | None = None,
                 rtt_ms: float | None = None, *, session_id: str | None = None) -> None:
        """A glasses input. Taps count from every authenticated glasses session, so a triple
        tap stops from any of them (L33, L1); everything else only from the active session."""
        k = ev.kind
        if k in TAPS:
            self._on_tap(ev, session_id)
            return
        if not self.is_active(session_id):
            return
        self._poll()
        now = self._now() if t_recv_ms is None else int(t_recv_ms)
        rtt = self.rtt_ms if rtt_ms is None else float(rtt_ms)
        if not self.connected:
            return
        ctx_pid = ev.ctx.proposal_id if ev.ctx is not None else None
        if k in ("ptt_down", "bt_ptt_down"):
            kind = "ptt" if k == "ptt_down" else "bt_ptt"
            old = self._open.pop(kind, None)
            if old is not None:
                self._end_press(old, now)
            self._open[kind] = _Press(kind, kind, now, int(ev.held_ms or 0),
                                      cr.est_start_ms(now, int(ev.held_ms or 0), rtt),
                                      ctx_pid, self.gen)
        elif k in ("ptt_up", "bt_ptt_up"):
            pr = self._open.pop("ptt" if k == "ptt_up" else "bt_ptt", None)
            if pr is not None:
                self._end_press(pr, now)
        elif k == "two_finger_hold":
            dur = int(ev.duration_ms or 0)
            pr = _Press("two_finger_hold", "two_finger_hold", now, dur,
                        cr.est_start_ms(now, dur, rtt), ctx_pid, self.gen, end_recv_ms=now,
                        duration_ms=dur)
            self._try_confirm(pr, None)
        elif k == "slide_back":
            if self._pending_dismiss is not None:
                self._pending_dismiss = None
                self._emit("undo", {"alert_id": None, "until_ms": now})
                self._toast("DISMISS UNDONE")

    def _end_press(self, pr: _Press, now: int) -> None:
        pr.end_recv_ms = now
        if pr.pending_confirm is not None:
            intent, pr.pending_confirm = pr.pending_confirm, None
            self._try_confirm(pr, intent)

    def _on_tap(self, ev: InputEvent, session_id: str | None = None) -> None:
        key = (session_id or "", ev.gesture_seq)     # gesture_seq is per glasses session
        n = self._tap_count.get(key, 0)
        n = max(n + 1 if ev.kind == "tap" else n, 2 if ev.kind == "double_tap" else 0,
                3 if ev.kind == "triple_tap" else 0)
        self._tap_count[key] = n
        if len(self._tap_count) > 32:
            for s in list(self._tap_count)[:-16]:            # insertion order: oldest first
                self._tap_count.pop(s, None)
        if n >= 3:                               # STOP first: it never waits on timers (SAF-2)
            self._pending_double = None          # double-tap dropped (C47)
            if key not in self._stopped_seqs:
                self._stopped_seqs.add(key)
                if len(self._stopped_seqs) > 64:
                    self._stopped_seqs = set(sorted(self._stopped_seqs)[-32:])
                self.stop("all", "temple")
            self._poll()
            return
        self._poll()
        if ev.kind == "double_tap" and self.connected and self.is_active(session_id):
            self._pending_double = (ev.gesture_seq, self._now() + self.cfg.double_tap_hold_ms)

    def _do_double_tap(self) -> None:
        p = self.live
        if p is not None:
            self._transition(p, "cancelled", "double-tap")
            self._toast("CANCELLED")
            return
        aid = self.displayed_alert
        al = self.world.alert(aid) if aid else None
        if al is None or not al.gesture_dismiss:
            return
        self._pending_dismiss = (aid, self._now() + self.cfg.undo_ms)
        self._emit("undo", {"alert_id": aid, "until_ms": self._pending_dismiss[1]})
        self._toast("DISMISSED · slide back to undo")

    # ------------------------------------------------------------------ voice
    def on_voice_session(self, msg: VoiceSessionStart | VoiceSessionStop) -> None:
        self._poll()
        if isinstance(msg, VoiceSessionStop):
            if cr.press_aborted(msg.reason):
                self._abort_press(msg.session_id, msg.reason)
            return
        if not self.connected:
            return
        kind = "bt_ptt" if msg.trigger == "bt_ptt" else "ptt"
        pr = self._open.get(kind)
        if pr is None or pr.end_recv_ms is not None:
            self._emit("voice.ignored", {"session_id": msg.session_id,
                                         "reason": "session outside a PTT window"})
            return
        pr.session_id = msg.session_id
        if msg.trigger == "text":
            pr.method = "text"
        self._sessions[msg.session_id] = pr

    def _abort_press(self, session_id: str, reason: str | None) -> None:
        """The glasses aborted this press (second finger, slide, cancel, ...; GLS-2): forget it,
        so neither a later ASR line nor the trailing `ptt_up` can confirm from it."""
        pr = self._sessions.pop(session_id, None)
        if pr is None:
            return
        for k, op in list(self._open.items()):
            if op is pr:
                del self._open[k]
        pr.pending_confirm = None
        self._emit("voice.ignored", {"session_id": session_id,
                                     "reason": f"press aborted ({reason})"})
        self._outcome(session_id, "NOOP", f"press aborted ({reason})")

    def on_voice_line(self, session_id: str, text: str, conf: float | None = None, *,
                      snr_db: float | None = None) -> None:
        """One ASR line (a `voice.final`) of the press; lines are joined (C101). `snr_db` is the
        VoiceService's press SNR estimate (L28 gate; the lowest one reported counts)."""
        self._poll()
        pr = self._sessions.get(session_id)
        now = self._now()
        if pr is None or (pr.end_recv_ms is not None
                          and now > pr.end_recv_ms + self.cfg.final_grace_ms):
            self._emit("voice.ignored", {"session_id": session_id, "reason": "no PTT window"})
            return
        pr.lines.append(text)
        if conf is not None:
            pr.asr_conf = conf if pr.asr_conf is None else min(pr.asr_conf, conf)
        if snr_db is not None:
            pr.snr_db = snr_db if pr.snr_db is None else min(pr.snr_db, snr_db)

    def on_voice_text(self, msg: VoiceText) -> None:
        """Headless text injection: accepted only inside an open PTT window (interfaces §3)."""
        self._poll()
        pr = self._sessions.get(msg.session_id)
        if pr is None or pr.end_recv_ms is not None:
            self._emit("voice.ignored", {"session_id": msg.session_id,
                                         "reason": "voice.text outside a PTT window"})
            return
        pr.lines.append(msg.text)

    def on_intent(self, intent: CommandIntent, draft: Draft | None = None) -> None:
        """The parsed result of a press (D4). `draft` overrides the configured resolver."""
        sid = intent.session_id
        kind = intent.kind                         # None: say_again/rejected with parsed null
        if kind == "safety_stop":                  # stops always apply (C101, L1), timers after
            ref = intent.parsed.asset_ref
            scope = "all"
            if ref not in (None, "all"):
                try:
                    scope = self.world.asset_for_ref(ref) or "all"
                except Exception:  # noqa: BLE001 - an unknown callsign stops everything
                    log.exception("asset_for_ref(%r) failed; stopping all", ref)
            src = "voice_spotting" if intent.parsed.stop_via == "spotting" else "voice"
            self.stop(scope, src)
            self._outcome(sid, "STOP_EXECUTED", scope)
            self._poll()
            return
        self._poll()
        pr = self._sessions.get(sid)
        if pr is None:
            self._outcome(sid, "NOOP", "no PTT window")
            return
        if pr.final_recv_ms is None:
            pr.final_recv_ms = self._now()
        if pr.asr_conf is None:
            pr.asr_conf = intent.utterance.asr_conf
        joined = cr.join_session(pr.lines)
        lines_confirm = bool(pr.lines) and cr.is_confirm_text(joined)
        intent_confirm = cr.is_confirm_text(intent.utterance.text)
        if lines_confirm or intent_confirm:
            if not (lines_confirm and intent_confirm):
                self._outcome(sid, "NOOP", "transcript disagreement")
                return
            if pr.end_recv_ms is None:
                pr.pending_confirm = intent        # evaluated at the press end (rule 5)
                return
            self._try_confirm(pr, intent)
            return
        if intent.result == "rejected":
            self._toast(f"REJECTED: \"{intent.reject_reason or 'Unsupported command'}\"",
                        "caution")
            self._outcome(sid, "REJECTED", intent.reject_reason or "")
            return
        if intent.result == "say_again":
            self._outcome(sid, "SAY_AGAIN" if kind in ("command", None) else "NOOP", "unparsed")
            return
        if kind == "response":
            self._on_response(pr, intent)
        elif kind == "command":
            self._on_command(pr, intent, draft)
        elif kind == "hud":
            self._emit("hud_cmd", intent)
            self._outcome(sid, "RESPONSE_APPLIED", "hud")
        elif kind == "query":
            self._emit("query", intent)
            self._outcome(sid, "RESPONSE_APPLIED", "query")
        else:
            self._outcome(sid, "NOOP", "")

    def on_panel_text(self, session_id: str, text: str, intent: CommandIntent,
                      draft: Draft | None = None) -> bool:
        """A typed presenter-panel press (`/ui/say`, `--demo --glasses`; L29). Commands,
        cancel, responses and stops apply as a `text` press on the active glasses session, but
        a typed confirm is refused (the presenter confirms on the glasses or with `/touch`).
        The press has its own slot, so it never ends an open glasses press. Returns False when
        refused."""
        if intent.kind == "safety_stop":
            self.on_intent(intent, draft)
            return True
        if cr.is_confirm_text(text) or cr.is_confirm_text(intent.utterance.text):
            self._poll()
            self._emit("confirm.rejected", {"proposal_id": self._live, "method": "panel",
                                            "rule": None, "reason": "typed confirm (L29)",
                                            "ts_ms": self._now()})
            self._outcome(session_id, "NOOP", "typed confirm refused (L29)")
            self._toast(PANEL_CONFIRM_HINT, "caution")
            return False
        self._poll()
        now = self._now()
        p = self.live
        ctx = p.id if p is not None and p.f.get("card_shown_ms") is not None else None
        held = 300
        pr = _Press("panel", "panel", now, held, cr.est_start_ms(now, held, 0.0), ctx, self.gen,
                    session_id=session_id, lines=[text])
        self._sessions[session_id] = pr
        self.on_intent(intent, draft)
        pr.end_recv_ms = self._now()
        pr.pending_confirm = None                  # a panel press can never confirm
        return True

    def _response_word(self, intent: CommandIntent) -> str:
        w = intent.parsed.verb or cr.normalize(intent.utterance.text)
        return w.replace("_", " ")

    def _on_response(self, pr: _Press, intent: CommandIntent) -> None:
        sid = intent.session_id
        w = self._response_word(intent)
        p = self.live
        if w == "cancel":                          # never gated by lockout/ctx (C101)
            if p is not None:
                self._transition(p, "cancelled", "voice cancel")
                self._toast("CANCELLED")
                self._outcome(sid, "RESPONSE_APPLIED", "cancel")
            else:
                self._outcome(sid, "NOOP", "no card")
            return
        if w == "confirm":                         # parser said confirm, the rule did not
            self._outcome(sid, "NOOP", "not an exact confirm")
            return
        if w == "say again" and p is not None:
            self._emit("card.rerender", {"proposal_id": p.id})
            self._outcome(sid, "RESPONSE_APPLIED", "say again")
            return
        if w in BARE:
            self._bare(sid, "say_again" if w == "say again" else w)
            return
        self._outcome(sid, "NOOP", f"unknown response {w!r}")

    def _bare(self, sid: str | None, verb: str) -> None:
        if self.live is not None:                  # the card hides the banner (C101)
            self._toast("NO ALERT")
            self._outcome(sid, "NOOP", "NO ALERT (card open)")
            return
        aid = self.displayed_alert or self.pinned_alert
        if aid is None or self.world.alert(aid) is None:
            self._toast("NO ALERT")
            self._outcome(sid, "NOOP", "NO ALERT")
            return
        if verb == "watch":
            self.pinned_alert = aid
        self._feedback(verb, aid, "voice")
        self._outcome(sid, "RESPONSE_APPLIED", verb)

    def _feedback(self, verb: str, alert_id: str, method: str) -> None:
        al = self.world.alert(alert_id)
        if al is None:
            return
        ref = al.ref
        tid = (getattr(ref, "track_id", None) or getattr(ref, "asset_id", None)
               or getattr(ref, "uid", None) or alert_id)
        self._emit("feedback", Feedback(track_id=tid, verb=verb, operator_id=self.cfg.operator_id,
                                        method=method, alert_id=alert_id, ts_ms=self._now()))

    def _on_command(self, pr: _Press, intent: CommandIntent, draft: Draft | None) -> None:
        sid = intent.session_id
        p = self.live
        if p is not None:                          # superseding command: rules 3-4 apply
            if p.f.get("card_shown_ms") is None or pr.est_start_ms < p.f["lockout_until_ms"] \
                    or pr.ctx_proposal_id != p.id:
                self._outcome(sid, "NOOP", "new command gated by lockout/card context")
                return
        if draft is None:
            if self.resolver is None:
                self._outcome(sid, "REJECTED", "no resolver")
                return
            res = self.resolver(intent)
            if isinstance(res, str):
                self._outcome(sid, "SAY_AGAIN", res)
                return
            draft = res
        if self.propose(draft, intent.intent_id) is not None:
            self._outcome(sid, "PROPOSED", draft.asset_id)
        else:
            self._outcome(sid, "REJECTED", "gate")

    # ------------------------------------------------------------------ proposals
    def propose(self, draft: Draft, intent_id: str) -> CommandProposal | None:
        """Gate-check `draft` and open its card (superseding any live proposal)."""
        now = self._now()
        checks = gate_mod.check(draft, self.world, self.cfg.gate, now)
        failed = [c for c in checks if not c.pass_]
        if failed:
            self._toast(f"REJECTED: {failed[0].msg}", "caution")
            return None
        p = self.live
        if p is not None:
            self._transition(p, "superseded", "new command")
        confirm_with = ["voice"]
        if self.cfg.temple_enabled:
            confirm_with.append("touch_temple")
        if self.cfg.touch_companion_enabled:
            confirm_with.append("touch_companion")
        f = dict(proposal_id=str(uuid.uuid4()), intent_id=intent_id, asset_id=draft.asset_id,
                 steps=draft.steps, resolved_target=draft.resolved_target,
                 readback=draft.readback, checks=checks, confirm_with=confirm_with,
                 nonce=secrets.token_hex(8), created_ms=now,
                 lockout_until_ms=now + self.cfg.expiry_ms,   # replaced at card_shown
                 expires_ms=now + self.cfg.expiry_ms,         # no card drawn in 10 s -> expired
                 card_shown_ms=None, state="proposed")
        np = _Prop(f, draft, self.gen)
        self.proposals[np.id] = np
        self._live = np.id
        self._emit("proposal.transition", {"proposal_id": np.id, "asset_id": draft.asset_id,
                                           "from": None, "to": "proposed", "reason": "created",
                                           "ts_ms": now})
        model = self._model(np)
        self._emit("proposal", model)
        return model

    def _view(self, p: _Prop) -> cr.ProposalView:
        return cr.ProposalView(p.id, p.f["nonce"], p.state, p.f.get("card_shown_ms"),
                               p.card_shown_gen, p.f["lockout_until_ms"], p.f["expires_ms"],
                               tuple(p.f["confirm_with"]))

    def _try_confirm(self, pr: _Press, intent: CommandIntent | None, *,
                     nonce: str | None = None) -> bool:
        p = self.live                              # callers have already run _poll()
        sid = pr.session_id
        if p is None:
            self._outcome(sid, "NOOP", "no card")
            return False
        pv = cr.PressView(pr.method, pr.est_start_ms, pr.ctx_proposal_id, pr.end_recv_ms,
                          pr.gen, pr.duration_ms, tuple(pr.lines), pr.final_recv_ms,
                          pr.asr_conf, None, pr.snr_db)
        v = cr.evaluate(self._view(p), pv, nonce=p.f["nonce"] if nonce is None else nonce,
                        active_gen=self.gen, cfg=self._rule_cfg)
        if not v.ok:
            self._emit("confirm.rejected", {"proposal_id": p.id, "method": pr.method,
                                            "rule": v.rule, "reason": v.reason,
                                            "ts_ms": self._now()})
            self._outcome(sid, "NOOP", f"confirm rejected (rule {v.rule}: {v.reason})")
            if v.reason.startswith(cr.TOO_LOUD):     # L28: the card stays; touch still confirms
                self._toast("TOO LOUD · TAP TO CONFIRM", "caution")
            return False
        now = self._now()
        conf = Confirmation(
            proposal_id=p.id, nonce=p.f["nonce"], method=pr.method,
            operator_id=self.cfg.operator_id, ts_ms=now,
            press=Press(ptt_down_recv_ms=pr.t_recv_ms, held_ms=pr.held_ms,
                        est_start_ms=max(0, pr.est_start_ms)),
            asr=ConfirmAsr(text_norm=v.text_norm, conf=pr.asr_conf, closed_grammar=None)
            if v.text_norm is not None else None,
            duration_ms=pr.duration_ms)
        p.confirmation = conf
        self._emit("confirmation", conf)
        self._transition(p, "confirmed", pr.method)
        self._outcome(sid, "RESPONSE_APPLIED", "confirm")
        try:
            return self._recheck_and_dispatch(p, now)
        except Exception as e:  # noqa: BLE001 - never leave a card stuck in `confirmed` (SAF-2)
            log.exception("dispatch of %s failed", p.id)
            self._dispatch_failed(p, e)
            return False

    def _recheck_and_dispatch(self, p: _Prop, now: int) -> bool:
        self._freeze_target(p)
        # Rule 7 re-checks what is actually dispatched: the frozen target, not the draft's (SAF-3).
        d = dataclasses.replace(p.draft, resolved_target=p.f["resolved_target"])
        checks = gate_mod.check(d, self.world, self.cfg.gate, now)
        failed = [c for c in checks if not c.pass_]
        p.f["checks"] = checks
        if failed:
            self._transition(p, "invalidated", f"gate re-check: {failed[0].name}")
            self._toast(f"NOT SENT — {failed[0].msg}", "caution")
            return False
        self._dispatch(p)
        return True

    def _dispatch_failed(self, p: _Prop, e: Exception) -> None:
        aid = p.f["asset_id"]
        t = self._tasks.get(aid)
        if t is not None and t.proposal_id == p.id:
            t.cancelled = True                     # authorize_motion is False from here on
        sent = p.state == "dispatched"             # some steps may have gone out
        self._settle_failed(p.id)
        if p.state == "confirmed":
            self._transition(p, "invalidated", f"dispatch error: {type(e).__name__}")
        try:
            self.adapter.cancel_tasks(aid)
        except Exception:  # noqa: BLE001
            log.exception("cancel_tasks(%s) after a dispatch error failed", aid)
        self._toast(f"{self._chip(aid)} TASK FAILED" if sent else "NOT SENT — ERROR", "caution")

    def _freeze_target(self, p: _Prop) -> None:
        tid = p.draft.track_id
        if tid is None:
            return
        tr = self.world.track(tid)
        if tr is None:
            return
        rt = p.f["resolved_target"]
        p.f["resolved_target"] = ResolvedTarget(lat=tr.geo.lat, lon=tr.geo.lon,
                                                alt_agl_m=rt.alt_agl_m, mgrs=rt.mgrs,
                                                label=rt.label, frozen_from_track=tid)

    def on_touch_companion(self, proposal_id: str, nonce: str, down_ms: int,
                           up_ms: int | None = None) -> bool:
        """`/ui/touch` hold (companion clock). Returns True if it confirmed."""
        self._poll()
        up = self._now() if up_ms is None else int(up_ms)
        pr = _Press("touch_companion", "touch_companion", int(down_ms), 0, int(down_ms),
                    proposal_id, None, end_recv_ms=up, duration_ms=up - int(down_ms))
        return self._try_confirm(pr, None, nonce=nonce)

    # ------------------------------------------------------------------ dispatch
    def _plan(self, p: _Prop) -> list[tuple]:
        steps = p.f["steps"]
        verbs = [s.verb for s in steps]
        rt = p.f["resolved_target"]
        d = p.draft

        def alt(s):
            return float(s.params.get("alt_agl_m", rt.alt_agl_m))
        if "search" in verbs:
            si = verbs.index("search")
            acts: list[tuple] = [("upload", si, d.area or [(rt.lat, rt.lon)], alt(steps[si]),
                                  "takeoff" in verbs)]
            if "takeoff" in verbs:
                acts.append(("arm", verbs.index("takeoff")))
            acts.append(("start", si))
            return acts
        acts = []
        for i, s in enumerate(steps):
            if s.verb == "takeoff":
                acts += [("arm", i), ("takeoff", i, alt(s)), ("wait_alt", i, alt(s))]
            elif s.verb == "goto":
                acts.append(("goto", i, alt(s)))
            elif s.verb in ("orbit", "observe"):
                acts.append((s.verb, i, float(s.params.get("radius_m", 100.0)), alt(s)))
            elif s.verb == "follow":
                acts.append(("follow", i, float(s.params.get("standoff_m", 30.0))))
            elif s.verb in ("rtl", "land"):
                acts.append((s.verb, i))
        return acts

    def _dispatch(self, p: _Prop) -> None:
        aid = p.f["asset_id"]
        old = self._tasks.get(aid)
        if old is not None:
            old.cancelled = True
            self.adapter.cancel_tasks(aid)
        self._transition(p, "dispatched", "gate re-check passed")
        t = _Task(p.id, aid, self._plan(p), confirm_seq=self._seq)
        self._tasks[aid] = t
        begin = getattr(self.adapter, "begin_task", None)      # optional (AssetPort)
        if begin is not None:
            try:
                begin(aid, p.id, [s.verb for s in p.f["steps"]])
            except Exception:  # noqa: BLE001 - display bookkeeping never blocks a dispatch
                log.exception("begin_task(%s) failed", aid)
        self._run_task(t)

    def _run_task_safe(self, t: _Task) -> None:
        try:
            self._run_task(t)
        except Exception:  # noqa: BLE001 - a failing step cancels its task, nothing else
            log.exception("task %s on %s failed", t.proposal_id, t.asset_id)
            t.cancelled = True
            self._settle_failed(t.proposal_id)
            try:
                self.adapter.cancel_tasks(t.asset_id)
            except Exception:  # noqa: BLE001
                log.exception("cancel_tasks(%s) failed", t.asset_id)
            self._toast(f"{self._chip(t.asset_id)} TASK FAILED", "caution")

    def _run_task(self, t: _Task) -> None:
        a = self.adapter
        p = self.proposals[t.proposal_id]
        rt = p.f["resolved_target"]
        kw = {"proposal_id": t.proposal_id}
        while t.actions and not t.cancelled:
            act = t.actions[0]
            op, idx = act[0], act[1]
            if op == "wait_alt":
                st = self.world.asset(t.asset_id)
                if st is None or st.landed or st.pos.alt_agl_m < self.cfg.takeoff_alt_frac * act[2]:
                    return
                t.actions.pop(0)
                continue
            if not self.authorize_motion(t.asset_id, t.proposal_id):
                t.cancelled = True
                return
            t.actions.pop(0)
            if op == "arm":
                e = a.arm(t.asset_id, step_idx=idx, **kw)
            elif op == "takeoff":
                e = a.takeoff(t.asset_id, act[2], step_idx=idx, **kw)
            elif op == "goto":
                e = a.goto(t.asset_id, rt.lat, rt.lon, act[2], step_idx=idx, **kw)
            elif op in ("orbit", "observe"):
                e = a.orbit(t.asset_id, rt.lat, rt.lon, act[2], act[3], step_idx=idx, verb=op,
                            **kw)
            elif op == "follow":
                e = a.follow(t.asset_id, p.draft.follow_uid or "", act[2], step_idx=idx, **kw)
            elif op == "upload":
                e = a.upload_mission(t.asset_id, act[2], act[3], takeoff=act[4], step_idx=idx,
                                     **kw)
            elif op == "start":
                e = a.start_mission(t.asset_id, step_idx=idx, **kw)
            elif op == "rtl":
                e = a.rtl(t.asset_id, step_idx=idx, **kw)
            else:
                e = a.land(t.asset_id, step_idx=idx, **kw)
            if e is not None:
                self.on_execution(e)

    def on_execution(self, e: Execution) -> None:
        """Execution lifecycle from the adapter (also used for the 'sent' results)."""
        self._emit("execution", e)
        if e.verb == "hold" and e.proposal_id is None:
            if e.status in ("rejected", "failed"):  # the operator must not believe it holds
                self._emit("hold_failed", {"asset_id": e.asset_id, "stop_id": e.stop_id,
                                           "status": e.status, "detail": e.detail,
                                           "ts_ms": self._now()})
                self._toast(f"{self._chip(e.asset_id)} HOLD FAILED · {e.detail}"[:60], "warning")
            return
        st = self._settled
        if st is not None and st[0] == e.proposal_id:
            if e.status in ("rejected", "failed"):       # whatever it showed before (R2-6)
                self._settle_failed(e.proposal_id)
            elif st[1] == "sent" and e.status in ("accepted", "in_progress", "completed"):
                st[1], st[2] = "acked", self._now()
        t = self._tasks.get(e.asset_id)
        if t is None or e.proposal_id != t.proposal_id:
            return
        if e.status in ("accepted", "in_progress", "completed"):
            t.acked = True
        if e.status in ("rejected", "failed") and not t.cancelled:
            t.cancelled = True
            self.adapter.cancel_tasks(e.asset_id)
            self._toast(f"{self._chip(e.asset_id)} TASK FAILED", "caution")

    def _settle_failed(self, proposal_id: str) -> None:
        """The settled card of a task that failed shows NO ACK, never a stale ACK (R2-6)."""
        st = self._settled
        if st is not None and st[0] == proposal_id:
            st[1], st[2] = "no_ack", self._now()

    def authorize_motion(self, asset_id: str, proposal_id: str | None) -> bool:
        """For the outbound classifier: may a MOTION message for `proposal_id` go to
        `asset_id` now? True only for the asset's current, uncancelled task whose proposal was
        DISPATCHED with a valid Confirmation made after the last stop on that asset (I1, I7)."""
        if proposal_id is None:
            return False
        t = self._tasks.get(asset_id)
        p = self.proposals.get(proposal_id)
        return (t is not None and not t.cancelled and t.proposal_id == proposal_id
                and p is not None and p.state == "dispatched" and p.confirmation is not None
                and t.confirm_seq > self._stop_seq.get(asset_id, -1))

    # ------------------------------------------------------------------ safety stop
    def stop(self, scope: str = "all", source: str = "companion") -> SafetyStop:
        """HOLD/ABORT/STOP: immediate, never gated (L1). Cancels repeating tasks and retries,
        then holds every scoped airborne asset whose link is not lost, and only then retires
        the card. Each asset is isolated, so one failing asset never blocks another's hold, and
        no state-machine error blocks a hold (SAF-2, SAF-12)."""
        now = self._now()
        try:
            ids = list(self.world.asset_ids()) if scope == "all" else [scope]
        except Exception:  # noqa: BLE001
            log.exception("world.asset_ids failed; holding the known task assets")
            ids = list(self._tasks)
        self._pending_double = None
        cancelled: list[str] = []
        for aid in ids:                                    # 1. cancel first (I7, L16)
            self._stop_seq[aid] = self._seq + 1
            t = self._tasks.get(aid)
            if t is not None and not t.cancelled:
                t.cancelled = True
                cancelled.append(t.proposal_id)
            try:
                cancelled += list(self.adapter.cancel_tasks(aid) or [])
            except Exception:  # noqa: BLE001 - the hold below still goes out
                log.exception("stop: cancel_tasks(%s) failed", aid)
        stop_id = str(uuid.uuid4())
        sent, not_sent, errors, execs = [], [], [], []
        for aid in ids:                                    # 2. hold
            try:
                a = self.world.asset(aid)
                if a is None:
                    continue
                airborne = (not a.landed) or a.armed or aid in self._tasks
                if not airborne:
                    continue
                if a.link.state == "lost":
                    not_sent.append(NotSent(asset_id=aid, reason="link_lost"))
                    continue
                execs.append(self.adapter.hold(aid, stop_id=stop_id))
                sent.append(aid)
            except Exception:  # noqa: BLE001 - never let one asset block the others
                log.exception("stop: hold(%s) failed", aid)
                errors.append(aid)
        for aid in ids:
            self._stop_seq[aid] = self._seq + 1
        p = self.live                                      # 3. retire the card last
        if p is not None:
            try:
                self._transition(p, "invalidated" if p.state == "confirmed" else "superseded",
                                 "safety stop")
            except Exception:  # noqa: BLE001
                log.exception("stop: retiring card %s failed", p.id)
                self._live = None
        self._settled = None                               # the stop toast replaces it
        ss = SafetyStop(stop_id=stop_id, scope=scope, source=source, ts_ms=now, asset_ids=sent,
                        not_sent=not_sent, cancelled_tasks=cancelled)
        self._emit("safety_stop", ss)
        for e in execs:
            if e is not None:
                self._emit("execution", e)
        if sent:
            self._toast("ALL HOLD" if scope == "all" else f"{self._chip(scope)} HOLD", "caution")
        for ns in not_sent:
            self._toast(f"{self._chip(ns.asset_id)} HOLD NOT SENT · LINK", "warning")
        for aid in errors:
            self._emit("hold_failed", {"asset_id": aid, "stop_id": stop_id, "status": "error",
                                       "detail": "hold not sent (error)", "ts_ms": now})
            self._toast(f"{self._chip(aid)} HOLD NOT SENT · ERROR", "warning")
        return ss

    # ------------------------------------------------------------------ hud projection
    def hud_proposal(self) -> dict | None:
        """`HudState.proposal` for the projector (WS-H), or None when no card is shown. The core
        is the single owner of the card state (RUN-7): `lockout`/`await_confirm` while live,
        then `sent` → `acked` (or `no_ack` after 3 s), `not_sent_timeout` or `cancelled`, shown
        for `SETTLE_MS`. A new card or a stop replaces a settled card."""
        now = self._now()
        p = self.live
        if p is not None:
            cs = p.f.get("card_shown_ms")
            lock_in = max(0, p.f["lockout_until_ms"] - now) if cs is not None else 0
            state = "lockout" if (cs is None or lock_in > 0) else "await_confirm"
            if p.state == "confirmed":
                state = "sent"
            return {"proposal_id": p.id, "rows": list(p.f["readback"].rows),
                    "expires_in_ms": max(0, p.f["expires_ms"] - now), "lockout_in_ms": lock_in,
                    "confirm_with": list(p.f["confirm_with"]), "state": state}
        st = self._settled
        if st is None or st[0] not in self.proposals:
            return None
        sp = self.proposals[st[0]]
        return {"proposal_id": sp.id, "rows": list(sp.f["readback"].rows), "expires_in_ms": 0,
                "lockout_in_ms": 0, "confirm_with": list(sp.f["confirm_with"]), "state": st[1]}
