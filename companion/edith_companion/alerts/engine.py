"""`AlertEngine`: one banner, ranked; suppression, flood collapse, budget, card-open queueing,
bare-response scoping and gesture dismiss (PLAN §3.5, hud.md §6–§7, voice.md §2/§5;
C10, C47, C81, C100, C101, C109, I8).

Wiring (WS-B). The engine is pure and clock-free: every call takes `now_ms`
(`ScaledClock.now_ms()`), and every mutating call returns `Effects` that the caller acts on:

    eng = AlertEngine(operator_id="op1")
    eff = eng.offer(alert, now, track=track)     # producers: perception / assets / tak
    eng.on_hud_event(hud_event, now)              # glasses `hud.event` (alert_shown/cleared, card_*)
    eng.set_card_open(True, now)                  # safety FSM: a proposal card is live
    eff = eng.respond("watch", now)               # voice bare response (C81/C101)
    eff = eng.gesture_dismiss(now)                # double_tap after the 400 ms hold, no card open
    eff = eng.slide_back(now)                     # input.event slide_back (undo window)
    eff = eng.tick(now)                           # ≥2 Hz: dwell, budget release, undo commit
    view = eng.view(now)                          # -> HudProjector.project(world, view)

    eff.feedback        -> publish each `Feedback` (bus → perception track status, tak retraction)
    eff.invalidate_card -> safety FSM: INVALIDATED (a WARNING arrived while a card was open)
    eff.toast           -> already reflected in `view().toast`; also log it
    eff.shown           -> alert_id that just took the banner (eventlog `alert.shown`)

Rules implemented here:
- Tier wins outright; within a tier a newcomer pre-empts only if it scores ≥ +0.2 and the
  current alert has been shown ≥3 s (`ranker.preempts`). Pre-empted alerts go back to the queue.
- DISMISS suppresses the track plus a 15 m same-class disc for 10 min; a later alert passes
  only if its tier escalates or its range closed ≥30% (C10, C99). The engine is the one owner
  of this suppression (L31): the disc is centred where the track was at dismiss time (its
  producer re-offers every update, which keeps the entry's position and range current) and is
  sticky for the dismissed track id. `suppressed()` exposes the disc test for CoT gating.
- Flood: more than 3 new alerts of one tier within 10 s collapse into one `<n> NEW` alert;
  later arrivals within 10 s of the last join are added. WARNINGs never collapse (each is shown
  on its own). `details` on a flood expands it back into the queue; `dismiss` dismisses all.
- Budget (C81, C100): ≤2 alerts shown in any 60 s, ≤20/h mission mean — a measured target,
  not a cap. An over-budget CAUTION/ADVISORY waits in the queue and is never dropped; WARNING
  bypasses. `budget()` reports the counters.
- Card open: CAUTION/ADVISORY queue (`+N`); a WARNING takes the banner and sets
  `invalidate_card`. Bare responses are NOOP + `NO ALERT` while a card is open.
- Bare responses apply to the alert the glasses report displayed (`alert_shown` not followed
  by `alert_cleared`), else to the alert WATCH pinned, else NOOP + `NO ALERT`.
- Gesture dismiss: refused on WARNING (`gesture_dismiss=false`); otherwise the alert is held
  for 3 s with `DISMISSED · slide back to undo`, then committed; `slide_back` restores it.
- Friend-associated tracks are never alerted (I8). Alerts never shown do not expire (C100): an
  alert's TTL (`expires_ms − created_ms`) runs from its first display; producers retract
  alerts with `clear(ref)`.
- Re-offering a live ref updates it in place (same alert_id, created/expiry kept). An
  escalation to WARNING flashes it, takes it out of a flood or a pending gesture undo, and
  invalidates an open card.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Literal

from edith_common import geo
from edith_common.models import Alert, AlertRef, Feedback, HudEvent, Track

from . import ranker
from . import row2 as row2_t
from .ranker import TIER_RANK

SUPPRESS_MS = 600_000
DISC_M = 15.0
CLOSURE_FRAC = 0.30
FLOOD_WINDOW_MS = 10_000
FLOOD_MIN = 4            # "more than 3" in the window
BUDGET_WINDOW_MS = 60_000
BUDGET_PER_WINDOW = 2
BUDGET_PER_HOUR = 20
UNDO_MS = 3_000
TOAST_MS = 3_000
FLASH_MS = 2_000

NO_ALERT = "NO ALERT"
NOT_AVAILABLE = "NOT AVAILABLE"
SAY_DETAILS = "SAY DETAILS"
DISMISSED_UNDO = "DISMISSED · slide back to undo"

Verb = Literal["watch", "mark", "dismiss", "details", "say_again"]
RefKey = tuple[str, str]


def ref_key(ref: AlertRef) -> RefKey:
    if ref.track_id is not None:
        return ("track", ref.track_id)
    if ref.asset_id is not None:
        return ("asset", ref.asset_id)
    return ("uid", ref.uid or "")


@dataclass
class Effects:
    """What the caller must do after an engine call."""
    feedback: list[Feedback] = field(default_factory=list)
    toast: str | None = None
    noop: bool = False
    reason: str | None = None
    invalidate_card: bool = False
    shown: str | None = None
    suppressed: bool = False
    alert_id: str | None = None     # offer: the live alert that now carries this ref
    created: bool = False           # offer: a new alert (not an in-place update)


@dataclass(frozen=True)
class AlertView:
    """Read-only snapshot for `HudProjector` (all times ScaledClock ms)."""
    current: Alert | None = None
    shown_since_ms: int | None = None
    flash_until_ms: int | None = None
    is_flood: bool = False
    members: tuple[Alert, ...] = ()
    queue: dict[str, int] = field(default_factory=lambda: {"warning": 0, "caution": 0,
                                                           "advisory": 0})
    pinned: Alert | None = None
    undo: tuple[str, int] | None = None          # (alert_id, until_ms)
    toast: tuple[str, int] | None = None         # (text, until_ms)
    card_open: bool = False

    @property
    def queue_count(self) -> int:
        return sum(self.queue.values())


@dataclass(frozen=True)
class BudgetStats:
    shown_60s: int
    shown_total: int
    per_hour: float
    held_over_budget: int
    limit_60s: int = BUDGET_PER_WINDOW
    limit_per_hour: int = BUDGET_PER_HOUR


@dataclass
class _Entry:
    alert: Alert
    cls: str | None = None
    pos: tuple[float, float] | None = None
    shown_since: int | None = None
    shown_once: bool = False
    flash_at: int | None = None
    members: list[_Entry] | None = None   # set ⇒ this entry is a flood alert
    expanded: bool = False                # re-queued from a flood: never re-collapsed

    @property
    def key(self) -> RefKey:
        return ref_key(self.alert.ref)


@dataclass
class _Supp:
    key: RefKey
    cls: str | None
    pos: tuple[float, float] | None
    tier_rank: int
    range_m: float | None
    until_ms: int


class AlertEngine:
    def __init__(self, operator_id: str = "operator") -> None:
        self.operator_id = operator_id
        self._live: dict[str, _Entry] = {}
        self._current: str | None = None
        self._card_open = False
        self._glasses_shown: str | None = None
        self._pinned: _Entry | None = None
        self._undo: tuple[_Entry, int, str] | None = None   # entry, until_ms, method
        self._supp: list[_Supp] = []
        self._arrivals: dict[str, deque[tuple[int, str]]] = {t: deque() for t in TIER_RANK}
        self._flood: dict[str, tuple[str, int]] = {}         # tier -> (flood alert_id, last join)
        self._shown_log: list[int] = []
        self._over_budget: set[str] = set()
        self._toast: tuple[str, int] | None = None
        self._t_first: int | None = None

    # ------------------------------------------------------------------ producers
    def offer(self, alert: Alert, now_ms: int, track: Track | None = None) -> Effects:
        """Offer a candidate alert. `track` (for track refs) gives class and position for the
        dismiss disc; a friend-associated track is refused (I8). Re-offering a live ref
        updates that alert in place (same alert_id), e.g. an escalation."""
        eff = Effects()
        if self._t_first is None:
            self._t_first = now_ms
        if track is not None and track.assoc_friend_uid is not None:
            eff.noop, eff.reason = True, "friend_associated"
            return eff
        alert = alert.model_copy(update={"score": ranker.score(alert.signals)})
        cls = track.cls if track is not None else None
        pos = (track.geo.lat, track.geo.lon) if track is not None else None
        if self._is_suppressed(alert, cls, pos, now_ms):
            eff.noop, eff.suppressed, eff.reason = True, True, "suppressed"
            return eff
        key = ref_key(alert.ref)
        existing = self._find(key)
        if existing is not None:
            self._update(existing, alert, cls, pos, now_ms, eff)
            self._select(now_ms, eff)
            return eff
        if self._pinned is not None and self._pinned.key == key:
            if TIER_RANK[alert.tier] <= TIER_RANK[self._pinned.alert.tier]:
                self._pinned.alert = self._keep_ids(self._pinned.alert, alert)
                self._pinned.cls, self._pinned.pos = cls or self._pinned.cls, pos or self._pinned.pos
                eff.alert_id = self._pinned.alert.alert_id
                return eff
        entry = _Entry(alert=alert, cls=cls, pos=pos)
        eff.alert_id, eff.created = alert.alert_id, True
        if alert.tier != "warning" and self._join_flood(entry, now_ms):
            self._select(now_ms, eff)
            return eff
        self._live[alert.alert_id] = entry
        if alert.tier != "warning":
            self._maybe_collapse(entry, now_ms)
        self._select(now_ms, eff)
        return eff

    def has(self, ref: AlertRef) -> bool:
        """Is an alert for `ref` live (banner, queue, flood, pending undo or WATCH pin)?"""
        key = ref_key(ref)
        return self._find(key) is not None or (self._pinned is not None
                                                and self._pinned.key == key)

    @staticmethod
    def _keep_ids(old: Alert, new: Alert) -> Alert:
        return new.model_copy(update={"alert_id": old.alert_id, "created_ms": old.created_ms,
                                      "expires_ms": old.expires_ms})

    def _update(self, e: _Entry, alert: Alert, cls, pos, now_ms: int, eff: Effects) -> None:
        old_rank = TIER_RANK[e.alert.tier]
        e.alert = self._keep_ids(e.alert, alert)
        e.cls, e.pos = cls or e.cls, pos or e.pos
        aid = eff.alert_id = e.alert.alert_id
        if TIER_RANK[alert.tier] <= old_rank:
            return
        if aid == self._current:
            e.flash_at = now_ms
        if alert.tier != "warning":
            return
        if aid not in self._live:            # flood member or pending undo: stands on its own
            if self._undo is not None and self._undo[0] is e:
                self._undo, self._toast = None, None
            self._detach_member(e)
            e.expanded = True
            self._live[aid] = e
        if self._card_open and aid == self._current:
            eff.invalidate_card = True
            self._card_open = False

    def _detach_member(self, m: _Entry) -> None:
        for fid, f in list(self._live.items()):
            if f.members is not None and m in f.members:
                f.members.remove(m)
                if not f.members:
                    self._retire(fid)
                else:
                    f.alert = self._flood_alert(f.alert.tier, f.members, fid)

    def clear(self, ref: AlertRef, now_ms: int) -> Effects:
        """Retract the alert for `ref` (link restored, track lost, task done)."""
        eff = Effects()
        key = ref_key(ref)
        for aid, e in list(self._live.items()):
            if e.key == key:
                self._retire(aid)
            elif e.members is not None:
                e.members = [m for m in e.members if m.key != key]
                if not e.members:
                    self._retire(aid)
                else:
                    e.alert = self._flood_alert(e.alert.tier, e.members, e.alert.alert_id)
        if self._pinned is not None and self._pinned.key == key:
            self._pinned = None
        self._select(now_ms, eff)
        return eff

    # ------------------------------------------------------------------ glasses / safety
    def on_hud_event(self, ev: HudEvent, now_ms: int) -> Effects:
        if ev.kind == "alert_shown":
            self._glasses_shown = ev.ref
        elif ev.kind == "alert_cleared":
            if self._glasses_shown == ev.ref:
                self._glasses_shown = None
        elif ev.kind == "card_shown":
            return self.set_card_open(True, now_ms)
        elif ev.kind == "card_cleared":
            return self.set_card_open(False, now_ms)
        return Effects()

    def set_card_open(self, is_open: bool, now_ms: int) -> Effects:
        eff = Effects()
        self._card_open = is_open
        if not is_open:
            self._select(now_ms, eff)
        return eff

    # ------------------------------------------------------------------ operator responses
    def respond(self, verb: Verb, now_ms: int, method: str = "voice") -> Effects:
        """A bare alert response (`watch`/`mark`/`dismiss`/`details`/`say_again`)."""
        eff = Effects()
        if self._card_open:
            eff.noop, eff.reason = True, "card_open"
            if verb != "say_again":      # say again targets the card (voice §5)
                self._set_toast(NO_ALERT, now_ms, eff)
            return eff
        target = self._displayed() or self._pinned
        if target is None:
            eff.noop, eff.reason = True, "no_alert"
            self._set_toast(NO_ALERT, now_ms, eff)
            return eff
        if verb not in target.alert.actions:
            if target.members is not None and verb in ("watch", "mark"):
                self._set_toast(SAY_DETAILS, now_ms, eff)
            else:
                self._set_toast(NOT_AVAILABLE, now_ms, eff)
            eff.noop, eff.reason = True, "action_not_offered"
            return eff
        aid = target.alert.alert_id
        if target.members is not None:            # flood alert
            if verb == "dismiss":
                for m in target.members:
                    self._emit(eff, m, "dismiss", method, now_ms)
                    self._suppress(m, now_ms)
                self._retire(aid)
            elif verb == "details":
                self._expand(target)
            self._select(now_ms, eff)
            return eff
        self._emit(eff, target, verb, method, now_ms)
        if verb == "watch":
            self._pinned = target
            self._retire(aid)
        elif verb == "mark":
            self._retire(aid)
        elif verb == "dismiss":
            self._suppress(target, now_ms)
            self._retire(aid)
            if self._pinned is target:
                self._pinned = None
        elif verb == "say_again" and aid == self._current:
            target.flash_at = now_ms
        self._select(now_ms, eff)
        return eff

    def gesture_dismiss(self, now_ms: int) -> Effects:
        """Double-tap DISMISS (after the companion's 400 ms hold, C47). Refused on WARNING;
        otherwise held 3 s for `slide_back` undo, then committed by `tick`."""
        eff = Effects()
        target = self._displayed()
        if self._card_open or target is None:
            eff.noop, eff.reason = True, "card_open" if self._card_open else "no_alert"
            return eff
        if not target.alert.gesture_dismiss:
            eff.noop, eff.reason = True, "gesture_dismiss_false"
            return eff
        self._commit_undo(now_ms, eff, force=True)
        self._retire(target.alert.alert_id)
        self._undo = (target, now_ms + UNDO_MS, "gesture")
        self._toast = (DISMISSED_UNDO, now_ms + UNDO_MS)
        eff.toast = DISMISSED_UNDO
        self._select(now_ms, eff)
        return eff

    def slide_back(self, now_ms: int) -> Effects:
        """Undo a pending gesture dismiss (within 3 s): the alert returns to the banner."""
        eff = Effects()
        if self._undo is None or now_ms >= self._undo[1]:
            self._commit_undo(now_ms, eff)
            eff.noop, eff.reason = True, "no_undo"
            return eff
        entry = self._undo[0]
        self._undo = None
        self._toast = None
        self._live[entry.alert.alert_id] = entry
        cur = self._live.get(self._current) if self._current else None
        if cur is None or TIER_RANK[cur.alert.tier] <= TIER_RANK[entry.alert.tier]:
            self._show(entry, now_ms, eff)
        return eff

    def tick(self, now_ms: int) -> Effects:
        eff = Effects()
        self._commit_undo(now_ms, eff)
        if self._toast is not None and now_ms >= self._toast[1]:
            self._toast = None
        self._select(now_ms, eff)
        return eff

    # ------------------------------------------------------------------ queries
    def view(self, now_ms: int) -> AlertView:
        cur = self._live.get(self._current) if self._current else None
        q = {t: 0 for t in TIER_RANK}
        for aid, e in self._live.items():
            if aid != self._current:
                q[e.alert.tier] += 1
        toast = self._toast if self._toast and now_ms < self._toast[1] else None
        undo = None
        if self._undo is not None and now_ms < self._undo[1]:
            undo = (self._undo[0].alert.alert_id, self._undo[1])
        flash = None
        if cur is not None and cur.shown_since is not None:
            flash = max(cur.shown_since, cur.flash_at or 0) + FLASH_MS
        return AlertView(
            current=cur.alert if cur else None,
            shown_since_ms=cur.shown_since if cur else None,
            flash_until_ms=flash,
            is_flood=bool(cur and cur.members is not None),
            members=tuple(m.alert for m in (cur.members or [])) if cur else (),
            queue={"warning": q["warning"], "caution": q["caution"], "advisory": q["advisory"]},
            pinned=self._pinned.alert if self._pinned else None,
            undo=undo, toast=toast, card_open=self._card_open)

    def budget(self, now_ms: int) -> BudgetStats:
        recent = sum(1 for t in self._shown_log if now_ms - t < BUDGET_WINDOW_MS)
        hours = max((now_ms - (self._t_first or now_ms)) / 3.6e6, 1 / 60)
        return BudgetStats(shown_60s=recent, shown_total=len(self._shown_log),
                           per_hour=round(len(self._shown_log) / hours, 3),
                           held_over_budget=len(self._over_budget))

    def suppressed(self, track: Track, now_ms: int) -> bool:
        """Is `track` inside a live DISMISS suppression (same track or 15 m same-class disc)?
        No overrides: this is the CoT publication gate (C99)."""
        return any(self._supp_match(s, ("track", track.track_id), track.cls,
                                    (track.geo.lat, track.geo.lon))
                   for s in self._supp if now_ms < s.until_ms)

    @property
    def card_open(self) -> bool:
        return self._card_open

    # ------------------------------------------------------------------ internals
    def _displayed(self) -> _Entry | None:
        if self._glasses_shown is not None and self._glasses_shown == self._current:
            return self._live.get(self._current)
        return None

    def _find(self, key: RefKey) -> _Entry | None:
        for e in self._live.values():
            if e.key == key and e.members is None:
                return e
            if e.members is not None:
                for m in e.members:
                    if m.key == key:
                        return m
        if self._undo is not None and self._undo[0].key == key:
            return self._undo[0]
        return None

    def _retire(self, aid: str) -> None:
        self._live.pop(aid, None)
        if self._current == aid:
            self._current = None

    def _eligible(self, e: _Entry, now_ms: int) -> bool:
        if e.alert.tier == "warning" or e.shown_once:
            return True
        recent = sum(1 for t in self._shown_log if now_ms - t < BUDGET_WINDOW_MS)
        if recent < BUDGET_PER_WINDOW:
            return True
        self._over_budget.add(e.alert.alert_id)
        return False

    def _select(self, now_ms: int, eff: Effects) -> None:
        for aid, e in list(self._live.items()):   # only alerts already shown can expire
            if e.shown_once and e.alert.expires_ms <= now_ms:
                self._retire(aid)
        cur = self._live.get(self._current) if self._current else None
        undo_pending = self._undo is not None and now_ms < self._undo[1]
        for e in sorted((e for a, e in self._live.items() if a != self._current),
                        key=lambda e: ranker.rank_key(e.alert)):
            warning = e.alert.tier == "warning"
            if (self._card_open or undo_pending) and not warning:
                break        # queues (+N) behind the card / the undo toast
            if not self._eligible(e, now_ms):
                continue     # over budget: stays queued, never dropped (C100)
            if cur is None or ranker.preempts(e.alert, cur.alert,
                                              now_ms - (cur.shown_since or now_ms)):
                self._show(e, now_ms, eff)
            break

    def _show(self, e: _Entry, now_ms: int, eff: Effects) -> None:
        cur = self._live.get(self._current) if self._current else None
        if cur is not None and cur is not e:
            cur.shown_since = None
        e.shown_since = now_ms
        e.flash_at = None
        if not e.shown_once:
            self._shown_log.append(now_ms)
            e.shown_once = True
            a = e.alert          # the TTL runs from first display (C100, PER-5)
            e.alert = a.model_copy(update={"expires_ms": now_ms + a.expires_ms - a.created_ms})
        self._current = e.alert.alert_id
        eff.shown = e.alert.alert_id
        if self._card_open and e.alert.tier == "warning":
            eff.invalidate_card = True
            self._card_open = False

    def _maybe_collapse(self, entry: _Entry, now_ms: int) -> None:
        tier = entry.alert.tier
        arr = self._arrivals[tier]
        arr.append((now_ms, entry.alert.alert_id))
        while arr and now_ms - arr[0][0] > FLOOD_WINDOW_MS:
            arr.popleft()
        members = [self._live[a] for _, a in arr
                   if a in self._live and self._live[a].members is None
                   and not self._live[a].expanded]
        if len(members) < FLOOD_MIN:
            return
        was_current = any(m.alert.alert_id == self._current for m in members)
        shown_since = self._live[self._current].shown_since if was_current else None
        for m in members:
            self._retire(m.alert.alert_id)
            m.shown_since = None
        fid = f"flood-{members[0].alert.alert_id}"[:128]
        flood = _Entry(alert=self._flood_alert(tier, members, fid), members=members,
                       shown_once=any(m.shown_once for m in members))
        self._live[fid] = flood
        if was_current:
            self._current, flood.shown_since = fid, shown_since
            flood.flash_at = now_ms
        self._flood[tier] = (fid, now_ms)
        arr.clear()

    def _join_flood(self, entry: _Entry, now_ms: int) -> bool:
        f = self._flood.get(entry.alert.tier)
        if f is None or f[0] not in self._live or now_ms - f[1] > FLOOD_WINDOW_MS:
            return False
        flood = self._live[f[0]]
        assert flood.members is not None
        flood.members.append(entry)
        flood.alert = self._flood_alert(entry.alert.tier, flood.members, f[0])
        self._flood[entry.alert.tier] = (f[0], now_ms)
        return True

    @staticmethod
    def _flood_alert(tier: str, members: list[_Entry], fid: str) -> Alert:
        newest = max(members, key=lambda m: (m.alert.created_ms, m.alert.alert_id))
        n = min(99, len(members))
        contacts = all(m.alert.kind == "new_contact" for m in members)
        return Alert(
            alert_id=fid, tier=tier, score=max(m.alert.score for m in members),
            kind=newest.alert.kind, label=f"{n} NEW", ref=newest.alert.ref,
            bearing_deg=None, range_m=None, ce_m=None,
            row2=row2_t.FLOOD_CONTACTS if contacts else row2_t.FLOOD_ALERTS,
            actions=["details", "dismiss"], gesture_dismiss=True,
            signals=newest.alert.signals, created_ms=min(m.alert.created_ms for m in members),
            expires_ms=max(m.alert.expires_ms for m in members))

    def _expand(self, flood: _Entry) -> None:
        self._retire(flood.alert.alert_id)
        self._flood.pop(flood.alert.tier, None)
        for m in flood.members or []:
            m.expanded = True
            self._live[m.alert.alert_id] = m

    def _emit(self, eff: Effects, e: _Entry, verb: str, method: str, now_ms: int) -> None:
        if e.alert.ref.track_id is None:
            return       # Feedback is per track; asset/uid alerts are handled locally
        eff.feedback.append(Feedback(track_id=e.alert.ref.track_id, verb=verb,
                                     operator_id=self.operator_id, method=method,
                                     alert_id=e.alert.alert_id, ts_ms=now_ms))

    def _suppress(self, e: _Entry, now_ms: int) -> None:
        self._supp = [s for s in self._supp if now_ms < s.until_ms]
        self._supp.append(_Supp(key=e.key, cls=e.cls, pos=e.pos,
                                tier_rank=TIER_RANK[e.alert.tier], range_m=e.alert.range_m,
                                until_ms=now_ms + SUPPRESS_MS))

    @staticmethod
    def _supp_match(s: _Supp, key: RefKey, cls: str | None,
                    pos: tuple[float, float] | None) -> bool:
        if s.key == key:
            return True
        if s.cls is None or cls != s.cls or s.pos is None or pos is None:
            return False
        return geo.range_m(s.pos[0], s.pos[1], pos[0], pos[1]) <= DISC_M

    def _is_suppressed(self, alert: Alert, cls: str | None, pos: tuple[float, float] | None,
                       now_ms: int) -> bool:
        key = ref_key(alert.ref)
        for s in self._supp:
            if now_ms >= s.until_ms or not self._supp_match(s, key, cls, pos):
                continue
            if TIER_RANK[alert.tier] > s.tier_rank:
                continue     # escalation override
            if (alert.range_m is not None and s.range_m
                    and alert.range_m <= (1 - CLOSURE_FRAC) * s.range_m + 1e-9):
                continue     # ≥30% range closure override
            return True
        return False

    def _commit_undo(self, now_ms: int, eff: Effects, force: bool = False) -> None:
        if self._undo is None or (not force and now_ms < self._undo[1]):
            return
        entry, _, method = self._undo
        self._undo = None
        self._emit(eff, entry, "dismiss", method, now_ms)
        self._suppress(entry, now_ms)

    def _set_toast(self, text: str, now_ms: int, eff: Effects) -> None:
        self._toast = (text, now_ms + TOAST_MS)
        eff.toast = text
