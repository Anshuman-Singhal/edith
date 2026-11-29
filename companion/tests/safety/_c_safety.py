"""Shared harness for the D3b safety tests (WS-C)."""

from __future__ import annotations

import itertools

from edith_common.models import HudEvent, InputEvent, VoiceSessionStart, VoiceText

from edith_companion.safety import InvariantMonitor, SafetyConfig, SafetyCore
from edith_companion.safety.testing import (
    FakeAdapter,
    FakeClock,
    SimpleWorld,
    make_alert,
    make_asset,
    make_draft,
    make_intent,
)

_LIVE = object()


class Harness:
    def __init__(self, *, temple_enabled: bool = False, landed: tuple[bool, bool] = (False, False),
                 authorize: bool = True, instant: bool = True):
        self.clock = FakeClock()
        self.world = SimpleWorld(self.clock)
        self.world.add_asset(make_asset("drone1", 1, landed=landed[0]))
        self.world.add_asset(make_asset("drone2", 2, landed=landed[1]))
        self.log: list[tuple[str, object]] = []
        self.monitor = InvariantMonitor()
        self.adapter = FakeAdapter(self.clock, world=self.world, sink=self._sink, instant=instant)
        self.core = SafetyCore(self.adapter, self.clock, self._emit, world=self.world,
                               config=SafetyConfig(temple_enabled=temple_enabled),
                               monitor=self.monitor)
        if authorize:
            self.adapter.authorize = self.core.authorize_motion
        self._sid = itertools.count(1)
        self._seq = itertools.count(1)

    # -------------------------------------------------------------- plumbing
    def _emit(self, kind, payload):
        self.log.append((kind, payload))

    def _sink(self, kind, payload):
        self.log.append((kind, payload))
        self.monitor.feed(kind, payload)

    def events(self, kind):
        return [p for k, p in self.log if k == kind]

    def toasts(self):
        return [p["text"] for p in self.events("toast")]

    def outcomes(self):
        return [p["outcome"] for p in self.events("voice.outcome")]

    @property
    def live(self):
        return self.core.live

    def state(self, pid):
        return self.core.proposals[pid].state

    def advance(self, ms: int):
        self.clock.advance(ms)
        self.adapter.advance()
        self.core.tick()

    # -------------------------------------------------------------- glasses inputs
    def _ctx(self, ctx):
        if ctx is _LIVE:
            p = self.core.live
            return {"proposal_id": p.id} if p is not None else {}
        return {} if ctx is None else {"proposal_id": ctx}

    def card_shown(self, pid=None):
        pid = pid or self.core.live.id
        self.core.on_hud_event(HudEvent(kind="card_shown", ref=pid, ts_ms=self.clock.t))

    def hud(self, kind, ref):
        self.core.on_hud_event(HudEvent(kind=kind, ref=ref, ts_ms=self.clock.t))

    def tap(self, kind, seq):
        self.core.on_input(InputEvent(kind=kind, gesture_seq=seq, pointer_count=1))

    def two_finger(self, duration_ms, ctx=_LIVE):
        self.core.on_input(InputEvent(kind="two_finger_hold", gesture_seq=next(self._seq),
                                      pointer_count=2, duration_ms=duration_ms,
                                      ctx=self._ctx(ctx)))

    def press(self, text, *, kind="response", verb=None, asset_ref=None, result="ok",
              stop_via=None, ctx=_LIVE, held_ms=300, method="ptt", hold_ms=0, final_ms=0,
              lines=None, draft=None, intent_text=None, end=True):
        """One PTT press: down → session.start → ASR line(s) → [hold] → up → [final] → intent.
        `method`: ptt | bt_ptt | text. Returns the session id."""
        sid = f"vs-{next(self._sid)}"
        down, up = ("bt_ptt_down", "bt_ptt_up") if method == "bt_ptt" else ("ptt_down", "ptt_up")
        trig = {"ptt": "ptt", "bt_ptt": "bt_ptt", "text": "text"}[method]
        self.core.on_input(InputEvent(kind=down, gesture_seq=next(self._seq), pointer_count=1,
                                      held_ms=held_ms, ctx=self._ctx(ctx)))
        self.core.on_voice_session(VoiceSessionStart(session_id=sid, trigger=trig))
        for ln in ([text] if lines is None else lines):
            if method == "text":
                self.core.on_voice_text(VoiceText(session_id=sid, text=ln))
            else:
                self.core.on_voice_line(sid, ln)
        if hold_ms:
            self.advance(hold_ms)
        if end:
            self.core.on_input(InputEvent(kind=up, gesture_seq=next(self._seq), pointer_count=1))
        if final_ms:
            self.advance(final_ms)
        it = make_intent(text if intent_text is None else intent_text, session_id=sid,
                         kind=kind, verb=verb, asset_ref=asset_ref, result=result,
                         stop_via=stop_via)
        self.core.on_intent(it, draft=draft)
        return sid

    def command(self, asset="drone1", verb="orbit", *, ctx=_LIVE, held_ms=300, **dk):
        a = self.world.asset(asset)
        d = make_draft(asset, verb, landed=a.landed, **dk)
        return self.press(f"{asset} {verb}", kind="command", verb=verb, asset_ref=asset,
                          ctx=ctx, held_ms=held_ms, draft=d)

    def open_card(self, asset="drone1", verb="orbit", *, shown=True, **dk):
        """Proposal + card_shown + lockout passed. Returns the proposal id."""
        self.command(asset, verb, ctx=None, **dk)
        pid = self.core.live.id
        if shown:
            self.card_shown(pid)
            self.advance(1000)
        return pid

    def confirm(self, **kw):
        return self.press("confirm", verb="confirm", **kw)

    def show_alert(self, alert_id="al-A", track_id="trk-1", tier="caution"):
        self.world.alerts[alert_id] = make_alert(alert_id, track_id, tier=tier, t_ms=self.clock.t)
        self.hud("alert_shown", alert_id)


LIVE = _LIVE
