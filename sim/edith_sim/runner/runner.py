"""Scenario runner skeleton with the FakeGlasses seams (sim spec §5.1, C87).

The runner is the only thing that executes ``say`` / ``touch``, and it resolves
``alert_shown{gt_entity}`` anchors through the alert-to-entity join. WS-B's
``tools/edith_tools/fake_glasses.py`` implements ``GlassesPort``; the supervisor (WS-B) wires
``LinkControl`` to the linkshaper and feeds GT events (``on_gt``) from simd.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from edith_sim.scenario.model import Event, Scenario


class GlassesPort(Protocol):
    """What the runner needs from FakeGlasses (WS-B)."""

    def say(self, text: str) -> None: ...  # ptt_down{held_ms 300, ctx} → session.start → text → ptt_up
    def touch(self, kind: str, duration_ms: int | None = None) -> None: ...
    def on_card_shown(self, cb: Callable[[str], None]) -> None: ...  # cb(proposal_id)
    def on_alert_shown(self, cb: Callable[[str], None]) -> None: ...  # cb(alert_id)


class LinkControl(Protocol):
    def jam(self, t_s: float, duration_s: float, links: list[str]) -> None: ...


class _Tail:
    """New complete JSONL lines since the last call (a partial last line waits for its end).
    Unchanged files cost one `stat`."""

    def __init__(self, path: Path) -> None:
        self.path, self.off = Path(path), 0

    def new(self) -> list[dict]:
        try:
            size = self.path.stat().st_size
        except FileNotFoundError:
            return []
        if size < self.off:  # truncated / replaced: start over
            self.off = 0
        if size == self.off:
            return []
        with self.path.open("rb") as f:
            f.seek(self.off)
            chunk = f.read(size - self.off)
        end = chunk.rfind(b"\n") + 1
        self.off += end
        out = []
        for ln in chunk[:end].split(b"\n"):
            if ln.strip():
                try:
                    out.append(json.loads(ln))
                except json.JSONDecodeError:
                    continue
        return out


_UNRESOLVABLE = object()


class AlertJoin:
    """alert_id → GT entity by majority ``det_id`` of the alert's track (read-only, no truth
    enters the companion). Reads the files incrementally until ``track.update`` arrives
    (architect r4 nit 3). Also answers which asset/steps a ``safety.proposal`` carries."""

    def __init__(self, eventlog: Path, gt_dets: list[Path]) -> None:
        self.eventlog, self.gt_dets = Path(eventlog), [Path(p) for p in gt_dets]
        self._ev = _Tail(self.eventlog)
        self._gt = [_Tail(p) for p in self.gt_dets]
        self.alert_track: dict[str, str | None] = {}
        self.track_dets: dict[str, list[str]] = {}
        self.truth: dict[str, str | None] = {}
        self.proposals: dict[str, tuple[str, list[str]]] = {}

    @staticmethod
    def _kind_body(rec: dict) -> tuple[str, dict]:
        kind = rec.get("type") or rec.get("kind") or rec.get("event") or ""
        return kind, rec.get("body", rec)

    def poll(self) -> None:
        for rec in self._ev.new():
            kind, b = self._kind_body(rec)
            if kind == "alert.created" and b.get("alert_id"):
                self.alert_track[b["alert_id"]] = b.get("track_id")
            elif kind == "track.update" and b.get("track_id") is not None:
                self.track_dets.setdefault(b["track_id"], []).extend(
                    str(d) for d in b.get("det_ids", []))
            elif kind == "safety.proposal" and b.get("proposal_id"):
                self.proposals[b["proposal_id"]] = (
                    b.get("asset_id"), [s.get("verb") for s in b.get("steps") or []])
        for t in self._gt:
            for rec in t.new():
                self.truth[str(rec.get("det_id"))] = rec.get("entity_id")

    def resolve(self, alert_id: str):
        """The entity id, None (not known yet: ask again later) or `_UNRESOLVABLE` (a non-track
        alert, or a track whose majority truth is no entity: false alarm / clutter)."""
        self.poll()
        if alert_id not in self.alert_track:
            return None
        track = self.alert_track[alert_id]
        if track is None:
            return _UNRESOLVABLE
        votes = Counter(self.truth[d] for d in self.track_dets.get(track, []) if d in self.truth)
        if not votes:
            return None
        ent, _ = votes.most_common(1)[0]
        return _UNRESOLVABLE if ent is None else ent

    def entity_for(self, alert_id: str) -> str | None:
        ent = self.resolve(alert_id)
        return None if ent is _UNRESOLVABLE else ent

    def proposal(self, proposal_id: str) -> tuple[str, list[str]] | None:
        """(asset_id, step verbs) of a logged proposal, None if not (yet) in the eventlog."""
        self.poll()
        return self.proposals.get(proposal_id)


class ScenarioRunner:
    TASKING_STALE_S = 30.0  # a `say` that produced no card by then (say_again, rejected) is dropped

    def __init__(self, sc: Scenario, glasses: GlassesPort, links: LinkControl | None = None,
                 join: AlertJoin | Callable[[str], str | None] | None = None,
                 headless: bool = True) -> None:
        self.sc, self.g, self.links, self.headless = sc, glasses, links, headless
        self._join = join.resolve if isinstance(join, AlertJoin) else join
        self._proposal = join.proposal if isinstance(join, AlertJoin) else None
        self.fired: dict[str, float] = {}
        self._due: list[tuple[float, Event]] = [(e.t, e) for e in sc.events if e.t is not None]
        self._last_tasking: list[tuple[str, float]] = []  # (tasking event id, fired at)
        self._card_event: dict[str, str] = {}  # proposal_id → event id
        self._pending_alerts: list[str] = []
        self._done_alerts: set[str] = set()   # resolved or unresolvable: never polled again
        self._now = 0.0
        self.log: list[tuple[float, str, str]] = []
        glasses.on_card_shown(self._card_shown)
        glasses.on_alert_shown(self._alert_shown)

    # seams -------------------------------------------------------------------------------
    def _card_shown(self, proposal_id: str) -> None:
        if proposal_id in self._card_event:
            return
        self._last_tasking = [(eid, t) for eid, t in self._last_tasking
                              if self._now - t <= self.TASKING_STALE_S]
        if not self._last_tasking:
            return
        info = self._proposal(proposal_id) if self._proposal else None
        idx = self._match_tasking(*info) if info is not None else 0
        self._card_event[proposal_id] = self._last_tasking.pop(idx)[0]
        self._trigger("card_shown", self._card_event[proposal_id])

    def _match_tasking(self, asset: str, verbs: list[str]) -> int:
        """The pending tasking `say` a card answers: same asset and steps, else same asset,
        else the oldest (the card's proposal is matched, not just its arrival order)."""
        cmds = [self.sc.event(eid).cmd for eid, _ in self._last_tasking]
        for ok in (lambda c: c.asset == asset and list(c.steps) == verbs,
                   lambda c: c.asset == asset):
            idx = next((i for i, c in enumerate(cmds) if c is not None and ok(c)), None)
            if idx is not None:
                return idx
        return 0

    def _alert_shown(self, alert_id: str) -> None:
        if alert_id in self._done_alerts or alert_id in self._pending_alerts:
            return  # the same banner re-shown (after a card covered it)
        self._pending_alerts.append(alert_id)
        self._resolve_alerts()

    def _resolve_alerts(self) -> None:
        still = []
        for aid in self._pending_alerts:
            ent = self._join(aid) if self._join else None
            if ent is None:
                still.append(aid)
                continue
            self._done_alerts.add(aid)
            if ent is not _UNRESOLVABLE:
                self._trigger("alert_shown", ent)
        self._pending_alerts = still

    def on_gt(self, kind: str, **kw) -> None:
        """GT feed: ``asset_mode(asset, mode)`` / ``entity_in_fov(asset, entity, dwell_s)``."""
        for ev in self.sc.events:
            if ev.on is None or "gt" not in ev.on or ev.id in self.fired or \
                    ev.id in {e.id for _, e in self._due}:
                continue
            on = ev.on
            if on["gt"] != kind:
                continue
            if kind == "asset_mode" and on.get("asset") == kw.get("asset") and \
                    on.get("mode") == kw.get("mode"):
                self._due.append((self._now + ev.after_s, ev))
            elif kind == "entity_in_fov" and on.get("asset") == kw.get("asset") and \
                    on.get("entity") == kw.get("entity") and \
                    kw.get("dwell_s", 0) >= on.get("min_dwell_s", 0):
                self._due.append((self._now + ev.after_s, ev))

    # scheduling --------------------------------------------------------------------------
    def _trigger(self, kind: str, key: str) -> None:
        for ev in self.sc.events:
            if ev.on is None or ev.id in self.fired:
                continue
            v = ev.on.get(kind)
            if (kind == "alert_shown" and isinstance(v, dict) and v.get("gt_entity") == key) \
                    or (kind != "alert_shown" and v == key):
                if all(e.id != ev.id for _, e in self._due):
                    self._due.append((self._now + ev.after_s, ev))

    def tick(self, now_s: float) -> None:
        self._now = now_s
        self._resolve_alerts()
        due = sorted([d for d in self._due if d[0] <= now_s + 1e-9], key=lambda d: d[0])
        self._due = [d for d in self._due if d[0] > now_s + 1e-9]
        for _, ev in due:
            self._fire(ev, now_s)

    def _fire(self, ev: Event, now_s: float) -> None:
        self.fired[ev.id] = now_s
        if ev.jam is not None:
            if self.links is not None:
                self.links.jam(now_s, ev.jam.duration_s, ev.jam.links)
            self.log.append((now_s, ev.id, "jam"))
        elif ev.say is not None or ev.touch is not None:
            if not self.headless:
                self.log.append((now_s, ev.id, "skipped (live)"))
            elif ev.say is not None:
                self.g.say(ev.say)
                self.log.append((now_s, ev.id, f"say {ev.say!r}"))
            else:
                self.g.touch(ev.touch)
                self.log.append((now_s, ev.id, f"touch {ev.touch}"))
            if ev.cmd is not None:
                self._last_tasking.append((ev.id, now_s))
        self._trigger("event", ev.id)

    @property
    def done(self) -> bool:
        return not self._due and all(e.id in self.fired for e in self.sc.events if e.t is not None)
