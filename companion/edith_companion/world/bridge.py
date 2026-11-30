"""Glue between the world model and WS-H/WS-F modules (D3c, D5 wiring; D6 completes it).

- `HudBridge` implements the gateway's `HudProjectorPort` with WS-H's real `HudProjector` +
  `AlertEngine`: each HUD tick builds a `hud.WorldView` from `World` and projects
  `HudState` from it and `AlertEngine.view(now)`; it also runs `AlertEngine.tick(now)` (≥2 Hz:
  the gateway projects at ≥2 Hz) and forwards `hud.event`s to the engine.
- `LinkAlerts` turns `asset.link` / TAK link changes into `link_lost` / `tak_link` CAUTION alerts
  (row 2 from `alerts.row2`) and clears them on recovery.
- Engine `Effects`: feedback → bus `feedback.<verb>` (TAK `on_feedback` consumes it);
  `invalidate_card` → bus `safety.invalidate` (the safety FSM, D3b, acts on it).
- `offer` logs `alert.created` only when the engine made a new alert; producers re-offer a
  live ref on every update (position, range, escalation), which is not a new alert.
- `last_state` is the last projected `HudState` (perception streams the inset's video).
- `task_steps`: each proposal's verbs from `safety.proposal`; the HUD view fills an asset's
  `task.steps` from it (AssetPorts reports only `step_idx` and `"<verb> <status>"`), so
  `task_active` can tell a finished task from a sub-step finishing (R2-3).
"""

from __future__ import annotations

import uuid
from typing import Any

from edith_common.models import Alert, AlertRef, AlertSignals, HudEvent, HudProposal, HudState

from edith_companion.alerts import row2
from edith_companion.alerts.engine import AlertEngine, Effects
from edith_companion.hud.projector import HudProjector
from edith_companion.hud.world_view import (
    LinksView,
    OperatorView,
    ToastView,
    VoiceView,
    WorldView,
)

__all__ = ["HudBridge", "LinkAlerts", "world_view"]

ALERT_TTL_MS = 10 * 60_000


TASK_STEPS_KEEP = 64


def _with_steps(a, steps: dict[str, tuple[str, ...]]):
    t = a.task
    if t.steps or t.proposal_id not in steps:
        return a
    return a.model_copy(update={"task": t.model_copy(update={"steps": list(steps[t.proposal_id])})})


def world_view(world, now_ms: int, task_steps: dict[str, tuple[str, ...]] | None = None
               ) -> WorldView:
    op = world.operator
    v = world.voice or {}
    toast = None
    if world.toast and world.toast_until_ms > now_ms:
        t = world.toast
        toast = ToastView(t["text"], t.get("tier", "advisory"), world.toast_until_ms,
                          stop="HOLD" in t["text"] or "STOP" in t["text"])
    return WorldView(
        ts_ms=now_ms,
        operator=OperatorView(op.lat, op.lon, op.heading_deg, op.heading_unc_deg),
        links=LinksView(tak=world.tak, gps="sim", rec=True),
        assets=tuple(_with_steps(a, task_steps or {}) for a in world.assets.values()),
        tracks=tuple(t for t in world.tracks.values() if not isinstance(t, dict)),
        teammates=tuple(t for t in world.teammates.values() if not isinstance(t, dict)),
        proposal=getattr(world, "proposal", None),
        proposal_phase=getattr(world, "proposal_phase", None),
        voice=VoiceView(v.get("state", "idle"), v.get("partial"), v.get("last_heard")),
        toast=toast,
        feeds=tuple(world.feeds),
    )


class HudBridge:
    def __init__(self, bus, engine: AlertEngine | None = None,
                 projector: HudProjector | None = None) -> None:
        self.bus = bus
        self.engine = engine or AlertEngine()
        self.projector = projector or HudProjector()
        self.now_ms = 0
        self.world = None
        self.safety = None  # SafetyCore: its hud_proposal() is the card block (D3b owns timing)
        self.last_state: HudState | None = None
        self.task_steps: dict[str, tuple[str, ...]] = {}
        bus.subscribe("glasses.hud.event", self._on_hud_event)
        bus.subscribe("safety.proposal", self._on_proposal)

    def _on_proposal(self, _topic: str, p) -> None:
        self.task_steps[p.proposal_id] = tuple(s.verb for s in p.steps)
        while len(self.task_steps) > TASK_STEPS_KEEP:
            del self.task_steps[next(iter(self.task_steps))]

    def apply(self, eff: Effects) -> Effects:
        for fb in eff.feedback:
            self.bus.publish(f"feedback.{fb.verb}", fb)
        if eff.invalidate_card:
            self.bus.publish("safety.invalidate", {"reason": eff.reason or "warning"})
        if eff.shown:
            self.bus.publish("alert.shown", {"alert_id": eff.shown})
        return eff

    def _on_hud_event(self, _topic: str, rec: dict) -> None:
        ev: HudEvent = rec["body"]
        self.apply(self.engine.on_hud_event(ev, max(self.now_ms, ev.ts_ms)))

    def offer(self, alert: Alert, now_ms: int, track=None) -> Effects:
        eff = self.engine.offer(alert, now_ms, track)
        if eff.alert_id is not None and self.world is not None:
            self.world.alerts[eff.alert_id] = alert.model_copy(update={"alert_id": eff.alert_id})
        if eff.created:
            self.bus.publish("alert.created", {"alert_id": alert.alert_id,
                                               "track_id": alert.ref.track_id,
                                               "alert_kind": alert.kind, "tier": alert.tier})
        self.apply(eff)
        if not eff.noop:
            self.bus.publish("hud.dirty", None)
        return eff

    def project(self, world, now_ms: int, seq: int) -> HudState:
        self.now_ms = now_ms
        self.apply(self.engine.tick(now_ms))
        self.world = world
        wv, av = world_view(world, now_ms, self.task_steps), self.engine.view(now_ms)
        hs = self.projector.project(wv, av)
        if self.safety is not None:          # the core owns the card state (RUN-7)
            hp = self.safety.hud_proposal()
            card = self.projector.card(HudProposal(**hp) if hp else None, wv, av)
            hs = hs.model_copy(update={"proposal": card})
        self.last_state = hs
        return hs


def _signals() -> AlertSignals:
    return AlertSignals(conf=1.0, novelty=0.0, proximity=0.0, closing=0.0, recency=1.0,
                        class_w=0.0, aoi=0.0)


class LinkAlerts:
    """CAUTION `link_lost` per asset and `tak_link` alerts (PLAN §3.5 tier table)."""

    def __init__(self, bus, bridge: HudBridge, world, clock) -> None:
        self.bus, self.bridge, self.world, self.clock = bus, bridge, world, clock
        self.live: dict[str, Alert] = {}
        bus.subscribe("asset.link", self._on_asset_link)
        bus.subscribe("tak.link", self._on_tak_link)

    def _alert(self, kind: str, label: str, ref: dict[str, Any], text: str) -> Alert:
        now = self.clock.now_ms()
        return Alert(alert_id=f"al-{uuid.uuid4().hex[:10]}", tier="caution", score=0.5,
                     kind=kind, label=label, ref=AlertRef(**ref), bearing_deg=None,
                     range_m=None, row2=text, actions=["dismiss"], gesture_dismiss=True,
                     signals=_signals(), created_ms=now, expires_ms=now + ALERT_TTL_MS)

    def _on_asset_link(self, _t: str, m: dict) -> None:
        aid, state = m["asset_id"], m["state"]
        a = self.world.assets.get(aid)
        chip = a.chip if a else aid
        if state == "lost" and aid not in self.live:
            fs = a.failsafe if a else None
            al = self._alert("link_lost", f"{chip} LINK", {"asset_id": aid},
                             row2.link_lost("lost", fs.dll_action if fs else None,
                                            fs.dll_countdown_s if fs else None))
            self.live[aid] = al
            self.bridge.offer(al, self.clock.now_ms())
        elif state == "ok" and aid in self.live:
            self.bridge.apply(self.bridge.engine.clear(self.live.pop(aid).ref,
                                                       self.clock.now_ms()))

    def _on_tak_link(self, _t: str, m: dict) -> None:
        state = m["state"]
        if state == "lost" and "tak" not in self.live:
            al = self._alert("tak_link", "TAK LINK", {"uid": "tak"}, row2.tak_link(True))
            self.live["tak"] = al
            self.bridge.offer(al, self.clock.now_ms())
        elif state == "ok" and "tak" in self.live:
            self.bridge.apply(self.bridge.engine.clear(self.live.pop("tak").ref,
                                                       self.clock.now_ms()))
