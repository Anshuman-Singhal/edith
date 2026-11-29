"""Safety-core wiring (D3b ⇄ D3a; WS-C wiring contract in docs/requests/c.md).

`SafetyWiring(companion, scenario)` builds `SafetyCore(AssetPorts, clock, emit, world=World,
resolver=…, monitor=InvariantMonitor)` and connects it:

| source | → core |
|---|---|
| `glasses.input.event` | `on_input(ev, t_recv_ms, rtt_ms)` |
| `glasses.voice.session.start/stop` | `on_voice_session` |
| `glasses.voice.text` (gateway already enforced the PTT window) | `on_voice_text`, then D4 `interpret` → `on_intent` |
| `glasses.hud.event` | `on_hud_event` (+ AlertEngine via HudBridge) |
| `session.open/closed` (glasses roles) | `on_glasses_connect/disconnect` (I4) |
| `glasses.rtt` | `on_rtt` |
| adapter executions | `on_execution` |
| `outbound.sent` | `InvariantMonitor.feed("outbound", …)` (wire witness, I1/I2/I7) |
| a tick task | `tick()` at 20 Hz |

`authorize_motion` is installed as every adapter gate's MOTION authority. Every emission is
published as `safety.<kind>` (logged to the eventlog, I5); `proposal`/`toast` also update the
world for the HUD. D4's `resolve()` is adapted to `safety.ports.Draft` here.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from edith_common.geo import SCENARIO_ORIGIN, Origin, enu_to_lla
from edith_common.models import CommandIntent, ResolvedTarget, Step

from edith_companion.assets.port import AssetPorts, square_area

log = logging.getLogger("edith.wiring")

__all__ = ["SafetyWiring", "scenario_context"]


def scenario_context(sc: dict | None) -> dict[str, Any]:
    """Origin, gazetteer points, AO polygon (lat, lon) and operator start from scenario YAML."""
    if not sc:
        return {"origin": SCENARIO_ORIGIN, "points": [], "ao": None, "operator": None}
    o = sc.get("origin") or {}
    origin = Origin(float(o.get("lat", SCENARIO_ORIGIN.lat)),
                    float(o.get("lon", SCENARIO_ORIGIN.lon)),
                    float(o.get("alt_msl", SCENARIO_ORIGIN.alt_msl_m)),
                    float(o.get("geoid_n_m", SCENARIO_ORIGIN.geoid_n_m)))

    def ll(e, n):
        lat, lon, _ = enu_to_lla(float(e), float(n), 0.0, origin)
        return (lat, lon)

    ao = [ll(e, n) for e, n in sc["ao"]] if sc.get("ao") else None
    op = None
    path = (sc.get("operator") or {}).get("path") or []
    if path:
        op = ll(path[0]["e"], path[0]["n"])
    return {"origin": origin, "points": list(sc.get("gazetteer") or []), "ao": ao,
            "operator": op}


class SafetyWiring:
    def __init__(self, comp, scenario: dict | None = None) -> None:
        from edith_companion.intent.normalize import Gazetteer
        from edith_companion.safety import InvariantMonitor, SafetyConfig, SafetyCore
        from edith_companion.safety.gate import GateConfig

        self.c = comp
        self.ctx = scenario_context(scenario)
        self.origin: Origin = self.ctx["origin"]
        self.gazetteer = Gazetteer(points=self.ctx["points"])
        if self.ctx["operator"]:
            comp.world.operator.lat, comp.world.operator.lon = self.ctx["operator"]
        ao = tuple(self.ctx["ao"]) if self.ctx["ao"] else None
        self.monitor = InvariantMonitor(on_violation=self._violation)
        self.ports = AssetPorts(comp.adapters, on_execution=self._on_execution)
        cfg = SafetyConfig(gate=GateConfig(ao_polygon=ao, geofence_polygon=ao))
        self.core = SafetyCore(self.ports, comp.clock, self._emit, world=comp.world,
                               resolver=self.resolve, config=cfg, monitor=self.monitor)
        for a in comp.adapters.values():
            a.gate.authorizer = self.core.authorize_motion
        bus = comp.bus
        bus.subscribe("glasses.input.event", self._on_input)
        bus.subscribe("glasses.voice.session.start", self._on_session)
        bus.subscribe("glasses.voice.session.stop", self._on_session)
        bus.subscribe("glasses.voice.text", self._on_text)
        bus.subscribe("glasses.hud.event", lambda _t, r: self._call(self.core.on_hud_event,
                                                                     r["body"]))
        bus.subscribe("glasses.rtt", lambda _t, r: self._call(self.core.on_rtt, r["rtt_ms"]))
        bus.subscribe("session.open", self._on_open)
        bus.subscribe("session.closed", self._on_closed)
        bus.subscribe("outbound.sent", lambda _t, r: self.monitor.feed("outbound", r))
        bridge = getattr(comp.gateway, "projector", None)
        if hasattr(bridge, "safety"):
            bridge.safety = self.core
        self._tick_task: asyncio.Task | None = None

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._tick_task = asyncio.get_running_loop().create_task(self._ticker(), name="safety")

    async def stop(self) -> None:
        if self._tick_task:
            self._tick_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._tick_task

    async def _ticker(self) -> None:
        while True:
            self._call(self.core.tick)
            self._sync_world()
            await asyncio.sleep(0.05)

    def _call(self, fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except Exception:  # noqa: BLE001 - one bad input never stops the companion
            log.exception("safety call %s failed", getattr(fn, "__name__", fn))
            self.c.bus.publish("safety.error", {"call": getattr(fn, "__name__", str(fn))})
            return None
        finally:
            self._sync_world()

    def _sync_world(self) -> None:
        w = self.c.world
        p = self.core.live_proposal()
        hp = self.core.hud_proposal()
        engine = self.c.modules.get("alerts")
        if (p is None) != (w.proposal is None) and engine is not None:
            with contextlib.suppress(Exception):
                engine.set_card_open(p is not None, self.c.clock.now_ms())
        if p != w.proposal or hp != w.hud_proposal:
            w.proposal, w.hud_proposal = p, hp
            w.changed()

    # ------------------------------------------------------------------ inputs
    def _on_input(self, _t: str, r: dict) -> None:
        self._call(self.core.on_input, r["body"], t_recv_ms=r["t_recv_ms"], rtt_ms=r["rtt_ms"])

    def _on_session(self, _t: str, r: dict) -> None:
        self._call(self.core.on_voice_session, r["body"])

    def _on_text(self, _t: str, r: dict) -> None:
        body = r["body"]
        self._call(self.core.on_voice_text, body)
        intent = self.interpret(body.text, body.session_id)
        if intent is not None:
            self.c.bus.publish("intent.parsed", intent)
            self._call(self.core.on_intent, intent)

    def _on_open(self, _t: str, r: dict) -> None:
        if r.get("role") in ("glasses", "emulator", "fake"):
            self._call(self.core.on_glasses_connect)

    def _on_closed(self, _t: str, r: dict) -> None:
        if r.get("role") in ("glasses", "emulator", "fake"):
            self._call(self.core.on_glasses_disconnect)

    def _on_execution(self, e) -> None:
        self._call(self.core.on_execution, e)

    # ------------------------------------------------------------------ outputs
    def _emit(self, kind: str, payload: Any) -> None:
        self.c.bus.publish(f"safety.{kind}", payload)
        if kind == "toast" and isinstance(payload, dict):
            now = self.c.clock.now_ms()
            self.c.world.toast = {"text": payload["text"], "tier": payload.get("tier",
                                                                               "advisory"),
                                  "until_in_ms": int(payload.get("until_in_ms", 3000))}
            self.c.world.toast_until_ms = now + int(payload.get("until_in_ms", 3000))
            self.c.world.changed()
        elif kind == "feedback":
            self.c.bus.publish(f"feedback.{payload.verb}", payload)
            engine = self.c.modules.get("alerts")
            if engine is not None and payload.verb in ("watch", "mark", "dismiss"):
                with contextlib.suppress(Exception):  # banner/suppression follow the response
                    engine.respond(payload.verb, self.c.clock.now_ms(), payload.method)
                self.c.world.changed()
        elif kind == "voice.outcome" and isinstance(payload, dict):
            self.c.world.voice = {"state": "idle", "last_heard": payload.get("outcome")}
            self.c.world.changed()

    def _violation(self, inv: str, detail: str) -> None:
        log.error("INVARIANT %s violated: %s", inv, detail)
        self.c.bus.publish("safety.invariant_violation", {"inv": inv, "detail": detail})

    # ------------------------------------------------------------------ D4 adapters
    def _parse_ctx(self):
        from edith_companion.intent import ParseContext

        op = self.c.world.operator
        return ParseContext(gazetteer=self.gazetteer, heading_snapshot_deg=op.heading_deg,
                            operator_pos=(op.lat, op.lon))

    def interpret(self, text: str, session_id: str | None) -> CommandIntent | None:
        from edith_companion.intent import interpret

        try:
            return interpret(text, "spoken", self._parse_ctx(), session_id=session_id,
                             engine="text")
        except Exception as e:  # noqa: BLE001
            self.c.bus.publish("intent.error", {"text": text, "error": repr(e)[:300]})
            return None

    def resolve(self, intent: CommandIntent):
        """D4 `resolve()` → `safety.ports.Draft` (or a reason string)."""
        from edith_common.models import Readback

        from edith_companion.intent.resolver import ResolveContext, resolve
        from edith_companion.safety.ports import Draft

        w = self.c.world
        op = w.operator
        assets: dict[str, dict] = {}
        for aid, a in w.assets.items():
            n = a.chip.lower().lstrip("d")
            for k in {aid, a.chip, a.chip.lower(), n, f"drone{n}"}:
                assets[k] = {"landed": a.landed}
        teammates = {getattr(t, "callsign", k): {"lat": t.pos.lat, "lon": t.pos.lon,
                                                 "uid": t.uid, "age_s": 0.0}
                     for k, t in w.teammates.items() if not isinstance(t, dict)}
        ctx = ResolveContext(origin=self.origin, operator_pos=(op.lat, op.lon),
                             heading_snapshot_deg=op.heading_deg, gazetteer=self.gazetteer,
                             teammates=teammates, assets=assets)
        try:
            res = resolve(intent, ctx)
        except Exception as e:  # noqa: BLE001
            return f"resolver error: {e!r}"[:200]
        if res.result != "ok":
            return res.reason or res.result
        aid = w.asset_for_ref(res.asset_id or "") or res.asset_id
        if aid not in w.assets:
            return f"unknown asset {res.asset_id}"
        st = w.assets[aid]
        rt_d = res.resolved_target or {"lat": st.pos.lat, "lon": st.pos.lon,
                                       "alt_agl_m": st.pos.alt_agl_m or 60.0,
                                       "mgrs": _mgrs(st.pos.lat, st.pos.lon), "label": "HOME"}
        rt = ResolvedTarget(**rt_d)
        steps = [Step(verb=s["verb"], params=dict(s.get("params", {}))) for s in res.steps]
        area = None
        for s in steps:
            if s.verb == "search":
                size = float(s.params.get("size_m", 300.0))
                name = rt.label.lower()
                for p in self.gazetteer.points:
                    if p["name"].lower() == name and p.get("area_m"):
                        size = float(p["area_m"])
                area = square_area(rt.lat, rt.lon, size, self.origin)
        rows = (list(res.rows) + ["", ""])[:2]
        return Draft(asset_id=aid, steps=steps, resolved_target=rt,
                     readback=Readback(rows=rows, spoken=res.spoken or rows[0]),
                     area=area, track_id=rt.frozen_from_track)


def _mgrs(lat: float, lon: float) -> str:
    from edith_common.geo import to_mgrs

    return to_mgrs(lat, lon, 5)
