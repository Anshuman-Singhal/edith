"""Safety-core wiring (D3b ⇄ D3a; docs/walkthroughs/voice.md).

`SafetyWiring(companion, scenario)` builds `SafetyCore(AssetPorts, clock, emit, world=World,
resolver=…, monitor=InvariantMonitor)` and connects it:

| source | → core |
|---|---|
| `glasses.input.event` (every session) | `on_input(ev, t_recv_ms, rtt_ms, session_id=…)`: taps from any session, the rest from the active one (L33) |
| `glasses.voice.session.start/stop` | active session: `on_voice_session` (a stop with an abort reason drops the press, GLS-2); every session: its `VoiceService` |
| `glasses.voice.text` (gateway already enforced the PTT window) | active session: `on_voice_text`, then D4 `interpret` → `on_intent`; other sessions: a `safety_stop` only (L33) |
| `glasses.hud.event` (active session) | `on_hud_event` (+ AlertEngine via HudBridge) |
| `session.open/closed` | `on_glasses_connect/disconnect(session_id)` (I4); the active one closing promotes the newest remaining session (L33) |
| `glasses.rtt` (active session) | `on_rtt` |
| adapter executions | `on_execution` |
| `outbound.sent` | `InvariantMonitor.feed("outbound", …)` (wire witness, I1/I2/I7) |
| a tick task (supervised) | `tick()` at 20 Hz |
| `glasses.binary.audio.up` + voice session/PTT records | that session's `VoiceService` (ASR) → `voice.partial`/`voice.final` to that session → `voice.service.safety_sink`: every line → `on_voice_line` (+ press SNR, L28), then D4 `interpret(…, "written")` → `on_intent`; an aborted press (L32) or a non-active session (L33) applies a `safety_stop` only |
| `ui.touch` (gateway `/ui/touch/down` → `/up`) | `on_touch_companion`; the verdict goes back in the record |
| `ui.stop` (gateway `POST /ui/stop`, every mode) | `stop("all", "companion")` |
| `ui.say` (loopback presenter panel, `--demo --glasses` only) | `on_panel_text`: a typed press on the active glasses session; a typed confirm is refused (L29) |
| `safety.hold_failed` / `safety.invariant_violation` | a WARNING alert / toast (SAF-6, SAF-18) |

Sessions (SAF-5, L33): `SafetyCore.active_session` is the single source of truth. The most
recent session is the active one; only it can confirm or command, and only its `hud.event`
(`card_shown`) and RTT count. Stops (triple tap, a spoken or typed stop) come from every
authenticated session. A late `session.closed` of a stale session never disconnects the active
one; when the active session closes and another is still open, the newest one is promoted.
The gateway closes a `glasses`/`emulator` session replaced by the same role (4409).

Home for the range-from-home gate check (SAF-13) is the adapter's (PX4 `HOME_POSITION`, else
the first position fix while landed or disarmed); until it is known, moving commands fail `HOME UNKNOWN`.

ASR (D10a → D3a): one `VoiceService` per glasses session (one shared ASR thread), so a press
on one session never cuts another's. `EDITH_ASR` picks the engine: `auto` (default; Moonshine
loaded at the first audio press when `./edith fetch voice` has run, else audio presses are
logged as `voice.unavailable`), `preload` (Moonshine loaded at start-up on a background thread;
the live `--mic` demo), `off`. `trigger: text` sessions never touch the service: headless
`voice.text` keeps going straight to the core (C87).

`authorize_motion` is installed as every adapter gate's MOTION authority. Every emission is
published as `safety.<kind>` (logged to the eventlog, I5); `proposal`/`toast` also update the
world for the HUD. D4's `resolve()` is adapted to `safety.ports.Draft` here.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from typing import Any

from edith_common.geo import SCENARIO_ORIGIN, Origin, enu_to_lla
from edith_common.models import CommandIntent, ResolvedTarget, Step

from edith_companion.assets.port import AssetPorts, square_area
from edith_companion.bus import supervised

log = logging.getLogger("edith.wiring")

__all__ = ["SafetyWiring", "scenario_context"]

GLASSES_ROLES = ("glasses", "emulator", "fake")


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
        self.core = SafetyCore(self.ports, comp.clock, self._emit, world=_GateWorld(comp),
                               resolver=self.resolve, config=cfg, monitor=self.monitor)
        for a in comp.adapters.values():
            a.gate.authorizer = self.core.authorize_motion
        bus = comp.bus
        act = self._from_active
        bus.subscribe("glasses.input.event", self._on_input)
        bus.subscribe("glasses.voice.session.start", self._on_session)
        bus.subscribe("glasses.voice.session.stop", self._on_session)
        bus.subscribe("glasses.voice.text", self._on_text)
        bus.subscribe("glasses.hud.event", act(lambda _t, r: self._call(self.core.on_hud_event,
                                                                         r["body"])))
        bus.subscribe("glasses.rtt", act(lambda _t, r: self._call(self.core.on_rtt,
                                                                   r["rtt_ms"])))
        bus.subscribe("session.open", self._on_open)
        bus.subscribe("session.closed", self._on_closed)
        bus.subscribe("outbound.sent", lambda _t, r: self.monitor.feed("outbound", r))
        bus.subscribe("glasses.binary.audio.up", self._on_audio)
        bus.subscribe("ui.touch", self._on_ui_touch)
        bus.subscribe("ui.say", self._on_ui_say)
        bus.subscribe("ui.stop", self._on_ui_stop)
        bus.subscribe("safety.hold_failed", self._on_hold_failed)
        bus.subscribe("safety.invalidate",                  # a WARNING kills the card (C47)
                      lambda _t, m: self._call(self.core.on_warning, (m or {}).get("reason")))
        self._say_n = 0
        self.asr_mode = os.environ.get("EDITH_ASR", "auto").strip().lower() or "auto"
        self.engine: Any = None             # the ASR engine (None: ASR off or not fetched)
        self.voices: dict[str, Any] = {}    # gateway session id -> its VoiceService
        self._pool = None                   # the one ASR worker thread, shared by the services
        self._retiring: set[asyncio.Task] = set()
        self._release_ctx = None            # ParseContext snapshot at the active PTT release
        self._asr_ctx = None
        self._voice_warned = False
        from edith_companion.voice.service import safety_sink

        self._sink = safety_sink(_Guarded(self), lambda: self._asr_ctx,
                                 on_intent=lambda i: bus.publish("intent.parsed", i),
                                 parse=self._parse_final, on_dropped=self._dropped)
        bridge = getattr(comp.gateway, "projector", None)
        if hasattr(bridge, "safety"):
            bridge.safety = self.core
        self._tick_task: asyncio.Task | None = None

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._tick_task = asyncio.get_running_loop().create_task(
            supervised("safety", self._ticker, bus=self.c.bus), name="safety")
        self._start_voice()

    def _start_voice(self) -> None:
        if self.asr_mode == "off":
            return
        from concurrent.futures import ThreadPoolExecutor

        from edith_companion.voice import models
        from edith_companion.voice.asr import LazyEngine

        why = models.missing("moonshine")
        if why is not None:
            log.info("ASR unavailable (%s); audio presses are ignored", why)
            self.c.bus.publish("voice.unavailable", {"reason": why})
            return
        self.engine = LazyEngine.moonshine()
        if self.asr_mode == "preload":
            loop = asyncio.get_running_loop()
            self.engine.preload(on_error=lambda e: loop.call_soon_threadsafe(self._asr_down, e))
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="edith-asr")
        self.c.bus.publish("voice.engine", {"engine": self.engine.name, "mode": self.asr_mode,
                                            "profile": self.engine.profile})

    def _asr_down(self, err: BaseException | None, session_id: str | None = None) -> None:
        """The ASR engine failed to load (RUN-14): say so on the bus and on the HUD, so a
        presenter can tell a broken ASR from a quiet mic. Audio presses are not transcribed."""
        why = f"ASR failed to load: {err!r}"[:300]
        if session_id is None:
            log.error("%s", why)
        self.c.bus.publish("voice.unavailable", {"reason": why, "session_id": session_id,
                                                 "mode": self.asr_mode})
        # caution, not warning: a WARNING kills the card (C47), and touch must still confirm it
        self._call(self.core.toast, "VOICE DOWN · USE TOUCH", "caution", 5_000)

    def _voice_for(self, gw_sid: str):
        """The VoiceService of one glasses session (built at its first audio press)."""
        from edith_companion.voice.service import VoiceService

        svc = self.voices.get(gw_sid)
        if svc is None:
            gw = self.c.gateway

            async def down(kind: str, body) -> None:
                await gw.send_to(gw_sid, kind, body)

            svc = VoiceService(self.engine, down, clock=self.c.clock, executor=self._pool,
                               on_final=lambda res: self._on_asr(gw_sid, res))
            self.voices[gw_sid] = svc
        return svc

    def _retire_voice(self, gw_sid: str) -> None:
        """The session closed: its open press is finalized as aborted (it may still stop, L32),
        then the service closes."""
        svc = self.voices.pop(gw_sid, None)
        if svc is None:
            return
        self._voice_call(svc.abort_open)

        async def retire() -> None:
            await svc.drain(10.0)
            await svc.close()

        t = asyncio.get_running_loop().create_task(retire(), name=f"voice.retire.{gw_sid}")
        self._retiring.add(t)
        t.add_done_callback(self._retiring.discard)

    async def stop(self) -> None:
        for t in list(self._retiring):
            t.cancel()
        for svc in list(self.voices.values()):
            with contextlib.suppress(Exception):
                await svc.close()
        self.voices.clear()
        if self._pool is not None:
            self._pool.shutdown(wait=False)
        if self.engine is not None:
            with contextlib.suppress(Exception):
                self.engine.close()
        if self._tick_task:
            self._tick_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._tick_task

    async def _ticker(self) -> None:
        while True:
            self._call(self.core.tick)               # _call syncs the world, guarded
            await asyncio.sleep(0.05)

    def _call(self, fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except Exception:  # noqa: BLE001 - one bad input never stops the companion
            log.exception("safety call %s failed", getattr(fn, "__name__", fn))
            self.c.bus.publish("safety.error", {"call": getattr(fn, "__name__", str(fn))})
            return None
        finally:
            try:
                self._sync_world()
            except Exception:  # noqa: BLE001 - a bad projection never kills the ticker (RUN-1)
                log.exception("safety world sync failed")

    def _guard(self, name: str, fn, *a):
        """Run a non-safety hook; an exception is logged and published, never swallowed."""
        try:
            return fn(*a)
        except Exception as e:  # noqa: BLE001
            log.exception("wiring hook %s failed", name)
            self.c.bus.publish("wiring.error", {"call": name, "error": repr(e)[:300]})
            return None

    def _sync_world(self) -> None:
        w = self.c.world
        p = self.core.live_proposal()
        hp = self.core.hud_proposal()
        engine = self.c.modules.get("alerts")
        if (p is None) != (w.proposal is None) and engine is not None:
            self._guard("alerts.set_card_open", engine.set_card_open, p is not None,
                        self.c.clock.now_ms())
        if p != w.proposal or hp != w.hud_proposal:
            w.proposal, w.hud_proposal = p, hp
            w.changed()

    # ------------------------------------------------------------------ inputs
    def _active(self, r: dict) -> bool:
        return r.get("session_id") == self.core.active_session

    def _on_input(self, _t: str, r: dict) -> None:
        sid = r.get("session_id")
        self._call(self.core.on_input, r["body"], t_recv_ms=r["t_recv_ms"], rtt_ms=r["rtt_ms"],
                   session_id=sid)                   # the core gates by session (L33)
        if r["body"].kind in ("ptt_up", "bt_ptt_up"):
            if self._active(r):
                self._release_ctx = self._parse_ctx()    # heading snapshot at PTT release
            svc = self.voices.get(sid)
            if svc is not None:
                self._voice_call(svc.press_end)      # after the core saw the release

    def _on_session(self, _t: str, r: dict) -> None:
        body = r["body"]
        sid = r.get("session_id")
        if self._active(r):
            self._call(self.core.on_voice_session, body)
        if getattr(body, "trigger", "text") == "text":
            return                                   # headless voice.text: core only (C87)
        if self.engine is None:
            if not self._voice_warned:
                self._voice_warned = True
                log.warning("audio press %s but no ASR engine (EDITH_ASR=%s; ./edith fetch "
                            "voice)", body.session_id, self.asr_mode)
            self.c.bus.publish("voice.unavailable", {"session_id": body.session_id,
                                                     "mode": self.asr_mode})
            return
        if r["type"] == "voice.session.start":
            if self.engine.error is not None:
                self._asr_down(self.engine.error, body.session_id)   # every press says so
                return
            self._voice_call(self._voice_for(sid).start_session, body)
        elif (svc := self.voices.get(sid)) is not None:
            self._voice_call(svc.stop_session, body)

    def _on_audio(self, _t: str, r: dict) -> None:
        svc = self.voices.get(r.get("session_id"))
        if svc is not None:
            self._voice_call(svc.audio_frame, r["header"], r["payload"])

    def _voice_call(self, fn, *a) -> None:
        try:
            fn(*a)
        except Exception:  # noqa: BLE001 - a bad frame never stops the companion
            log.exception("voice call %s failed", getattr(fn, "__name__", fn))

    def _on_asr(self, gw_sid: str, res) -> None:
        """A session's VoiceService final: log it, then `safety_sink` (every line + press SNR to
        the core, L28; then the D4 `written` parse). An aborted press (L32) or a session that
        is not the active one (L33) applies only a stop."""
        if not res.lines and self.engine is not None and self.engine.error is not None:
            self._asr_down(self.engine.error, res.session_id)     # lazy load failed (RUN-14)
        active = gw_sid == self.core.active_session
        self.c.bus.publish("voice.final", {
            "session_id": res.session_id, "gw_session": gw_sid, "text": res.text,
            "lines": list(res.lines), "conf": res.conf, "engine": res.engine,
            "snr_db": None if res.snr_db is None else round(res.snr_db, 1),
            "frames": res.frames, "preroll_frames": res.preroll_frames, "dropped": res.dropped,
            "end_to_final_ms": None if res.end_to_final_ms is None
            else round(res.end_to_final_ms, 1), "aborted": res.aborted, "active": active})
        if active:
            self._asr_ctx, self._release_ctx = self._release_ctx or self._parse_ctx(), None
        else:
            self._asr_ctx = self._parse_ctx()
        self._sink(res, stop_only=not active)

    def _parse_final(self, res, ctx):
        return self.interpret(res.text, res.session_id, profile=res.profile, ctx=ctx,
                              engine=res.engine, asr_conf=res.conf, model_sha=res.model_sha)

    def _dropped(self, res, intent) -> None:
        why = "press aborted (L32)" if getattr(res, "aborted", False) else \
            "not the active glasses session (L33)"
        self.c.bus.publish("voice.ignored", {"session_id": res.session_id,
                                             "kind": intent.kind, "reason": why})

    def _on_ui_say(self, _t: str, r: dict) -> None:
        """Presenter panel (gateway `/ui/say`, loopback + token + `--demo --glasses` only): the
        typed text is one press on the active glasses session (`SafetyCore.on_panel_text`), so
        nothing is injectable over the WS. Commands, cancel and stops apply; a typed confirm is
        refused (L29: confirm on the glasses, or `/touch`)."""
        from edith_companion.safety.core import PANEL_CONFIRM_HINT

        self._say_n += 1
        sid = f"vs-panel-{self._say_n}"
        text = r["text"]
        self.c.bus.publish("voice.final", {"session_id": sid, "text": text, "conf": None,
                                           "engine": "text-panel",
                                           "t_recv_ms": self.c.clock.now_ms()})
        intent = self.interpret(text, sid)
        if intent is None:
            r["error"] = "unparsed"
            return
        self.c.bus.publish("intent.parsed", intent)
        ok = self._call(self.core.on_panel_text, sid, text, intent)
        if ok is None:                               # the core raised (logged by _call), R2-5
            r["error"] = "core_error"
        elif ok is False:
            r["error"], r["hint"] = "typed_confirm_refused", PANEL_CONFIRM_HINT.lower()
        else:
            r["result"] = sid

    def _on_ui_touch(self, _t: str, r: dict) -> None:
        """`/ui/touch` hold on the companion (touch_companion): confirm the live card by id.
        The verdict goes back to the gateway in `r["result"]`/`r["reason"]` (SAF-10)."""
        p = self.core.live
        pid = r.get("proposal_id")
        if p is None or pid != p.id:
            r["result"], r["reason"] = False, "no such live card"
            self.c.bus.publish("safety.confirm.rejected", {"proposal_id": pid,
                                                           "method": "touch_companion",
                                                           "rule": 1,
                                                           "reason": "no such live card"})
            return
        ok = self._call(self.core.on_touch_companion, pid, p.f["nonce"], int(r["down_ms"]),
                        int(r["up_ms"])) is True
        r["result"], r["reason"] = ok, "confirmed" if ok else "refused by the confirm rule"

    def _on_ui_stop(self, _t: str, r: dict) -> None:
        ss = self._call(self.core.stop, "all", "companion")
        r["result"] = ss.model_dump(mode="json") if ss is not None else None
        if ss is None:
            r["error"] = "core error"

    def _on_hold_failed(self, _t: str, m: dict) -> None:
        """A hold that failed or was never sent is a WARNING (SAF-6): the operator must not
        believe the drone holds."""
        from edith_common.models import Alert, AlertRef, AlertSignals

        bridge = getattr(self.c.gateway, "projector", None)
        a = self.c.world.assets.get(m["asset_id"])
        chip = a.chip if a is not None else None
        if not hasattr(bridge, "offer") or not chip:
            return
        now = self.c.clock.now_ms()
        al = Alert(alert_id=f"al-hold-{m['asset_id']}-{now}", tier="warning", score=1.0,
                   kind="task_status", label=f"{chip} TASK", ref=AlertRef(asset_id=m["asset_id"]),
                   bearing_deg=None, range_m=None, row2=f"HOLD FAILED · {m.get('detail', '')}"[:40],
                   actions=["dismiss"], gesture_dismiss=False,
                   signals=AlertSignals(conf=1.0, novelty=0.0, proximity=0.0, closing=0.0,
                                        recency=1.0, class_w=0.0, aoi=0.0),
                   created_ms=now, expires_ms=now + 600_000)
        try:
            bridge.offer(al, now)
        except Exception:  # noqa: BLE001 - the toast already went out
            log.exception("hold-failed alert")

    def _on_text(self, _t: str, r: dict) -> None:
        body = r["body"]
        active = self._active(r)
        if active:
            self._call(self.core.on_voice_text, body)
        intent = self.interpret(body.text, body.session_id)
        if intent is None:
            return
        self.c.bus.publish("intent.parsed", intent)
        if active or intent.kind == "safety_stop":    # a stop from any session (L33)
            self._call(self.core.on_intent, intent)
        else:
            self.c.bus.publish("voice.ignored", {"session_id": body.session_id,
                                                 "kind": intent.kind,
                                                 "reason": "not the active glasses session"})

    def _from_active(self, handler):
        """Only the active glasses session's records reach `handler` (SAF-5)."""
        def h(t: str, r: dict) -> None:
            if self._active(r):
                handler(t, r)
        return h

    def _on_open(self, _t: str, r: dict) -> None:
        if r.get("role") in GLASSES_ROLES:
            self._call(self.core.on_glasses_connect, r.get("session_id"))

    def _on_closed(self, _t: str, r: dict) -> None:
        sid = r.get("session_id")
        self._retire_voice(sid)
        if r.get("role") in GLASSES_ROLES and sid == self.core.active_session:
            self._call(self.core.on_glasses_disconnect, sid)
            nxt = [s.session_id for s in self.c.gateway.sessions.values()
                   if s.role in GLASSES_ROLES and not s.dead and s.session_id != sid]
            if nxt:                                  # promote the newest remaining (L33)
                self._call(self.core.on_glasses_connect, nxt[-1])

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
                eff = self._guard("alerts.respond", engine.respond, payload.verb,
                                  self.c.clock.now_ms(), payload.method)
                bridge = getattr(self.c.gateway, "projector", None)
                if eff is not None and hasattr(bridge, "apply"):
                    # the core already published this feedback; keep only the engine's others
                    # (a flood alert's members) and its shown/invalidate effects (RUN-13)
                    eff.feedback = [f for f in eff.feedback if f.track_id != payload.track_id]
                    self._guard("bridge.apply", bridge.apply, eff)
                self.c.world.changed()
        elif kind == "hud_cmd" and payload.parsed is not None:
            proj = self.c.modules.get("hud")
            if proj is not None and self._guard("hud.apply_cmd", proj.settings.apply_cmd,
                                                payload.parsed.verb or "",
                                                payload.parsed.params.model_dump(exclude_none=True)):
                self.c.world.changed()
        elif kind == "voice.outcome" and isinstance(payload, dict):
            self.c.world.voice = {"state": "idle", "last_heard": payload.get("outcome")}
            self.c.world.changed()

    def _violation(self, inv: str, detail: str) -> None:
        log.error("INVARIANT %s violated: %s", inv, detail)
        self.c.bus.publish("safety.invariant_violation", {"inv": inv, "detail": detail})
        # PLAN §3.4 (SAF-18); a WARNING toast also kills the live card (C47)
        self._call(self.core.toast, f"SAFETY FAULT · {inv}", "warning", 5_000)

    # ------------------------------------------------------------------ D4 adapters
    def _parse_ctx(self):
        from edith_companion.intent import ParseContext

        op = self.c.world.operator
        return ParseContext(gazetteer=self.gazetteer, heading_snapshot_deg=op.heading_deg,
                            operator_pos=(op.lat, op.lon))

    def interpret(self, text: str, session_id: str | None, *, profile: str = "spoken",
                  ctx=None, engine: str = "text", **kw) -> CommandIntent | None:
        """D4 parse. Headless `voice.text` is `spoken`; Moonshine text is `written` (C66)."""
        from edith_companion.intent import interpret

        try:
            return interpret(text, profile, ctx or self._parse_ctx(), session_id=session_id,
                             engine=engine, **kw)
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


class _Guarded:
    """The core as `safety_sink` sees it: every call goes through `SafetyWiring._call` (logged,
    never raised, world synced)."""

    def __init__(self, w: SafetyWiring) -> None:
        self._w = w

    def __getattr__(self, name: str):
        fn = getattr(self._w.core, name)
        return lambda *a, **kw: self._w._call(fn, *a, **kw)


class _GateWorld:
    """The core's WorldView: the companion World, except that home comes from the adapter
    (HOME_POSITION / first fix on the ground), never from the first telemetry (SAF-13)."""

    def __init__(self, comp) -> None:
        self._w = comp.world
        self._ad = comp.adapters

    def __getattr__(self, name: str):
        return getattr(self._w, name)

    def home(self, asset_id: str) -> tuple[float, float] | None:
        a = self._ad.get(asset_id)
        return a.home if a is not None else self._w.home(asset_id)


def _mgrs(lat: float, lon: float) -> str:
    from edith_common.geo import to_mgrs

    return to_mgrs(lat, lon, 5)
