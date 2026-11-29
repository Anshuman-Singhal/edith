"""Safety core (WS-C, D3b): gate, proposal FSM, confirm rule, safety stop, invariant monitor.

PLAN §3.4, voice §5, interfaces §3–§4/§6; L1, L16, C48, C50, C64, C85, C101, C109.

Public API (the companion runtime, WS-B D3a, wires these)
-------------------------------------------------------
    core = SafetyCore(adapter: AssetPort, clock: Clock, emit: Emit, *, world: WorldView,
                      resolver: Resolver | None = None, config: SafetyConfig | None = None,
                      monitor: InvariantMonitor | None = None)

Inputs (call in arrival order; every call first runs the timers against `clock.now_ms()`):
    core.on_input(InputEvent, t_recv_ms=None, rtt_ms=None)   ptt/bt_ptt down/up, two_finger_hold,
                                                             tap/double_tap/triple_tap, slide_back
    core.on_voice_session(VoiceSessionStart | VoiceSessionStop)  binds session_id to the OPEN
                                                             press (else ignored)
    core.on_voice_line(session_id, text, conf=None)          each ASR final line of the press
    core.on_voice_text(VoiceText)                            headless injection; only inside an
                                                             open PTT window
    core.on_intent(CommandIntent, draft=None)                the D4 parse of the press
    core.on_hud_event(HudEvent)                              card_shown (required for confirm),
                                                             card_cleared, alert_shown/_cleared
    core.on_touch_companion(proposal_id, nonce, down_ms, up_ms=None)   `/ui/touch` hold
    core.on_panel_text(session_id, text, intent)             presenter panel press (L29: a
                                                             typed confirm is refused)
    core.on_glasses_connect(session_id) / on_glasses_disconnect(session_id)
                                                             I4: the card dies with the
                                                             session; a stale session's close
                                                             is ignored (SAF-5)
    core.on_rtt(ms)                                          from sys.pong (press-start estimate)
    core.on_warning(alert_id)                                a WARNING invalidates the card
    core.on_execution(Execution)                             adapter lifecycle after "sent"
    core.stop(scope="all"|asset_id, source)                  HOLD ALL button etc.; immediate
    core.tick()                                              ≥10 Hz
Queries:
    core.authorize_motion(asset_id, proposal_id) -> bool     the outbound classifier calls this
                                                             before EVERY MOTION send (I1, I7)
    core.live_proposal() -> CommandProposal | None ; core.hud_proposal() -> HudState.proposal

Emissions `emit(kind, payload)`: "proposal" (CommandProposal snapshot), "proposal.transition"
(dict from/to/reason), "confirmation" (Confirmation), "confirm.rejected" (dict rule/reason),
"safety_stop" (SafetyStop), "execution" (Execution), "feedback" (Feedback), "toast"
({text, tier, until_in_ms}), "card.rerender", "undo", "hud_cmd"/"query" (CommandIntent),
"voice.outcome" ({session_id, outcome: PROPOSED|SAY_AGAIN|REJECTED|STOP_EXECUTED|
RESPONSE_APPLIED|NOOP, detail}), "voice.ignored", "glasses", "hold_failed" ({asset_id, stop_id,
status, detail}: raise a WARNING), "error" (a timer failed and was isolated). Persist all of
them to the eventlog (I5).

Contracts the runtime must keep:
  * A confirm needs ASR lines: feed every `voice.final` line (or the injected `voice.text`) via
    `on_voice_line`/`on_voice_text`; the intent's text alone never confirms.
  * The adapter is non-blocking: `AssetPort` methods return an `Execution` ("sent") at once.
    Mission upload happens only inside dispatch (after Confirmation); search = upload →
    [arm] → start. Composed landed tasks (C09): arm → takeoff → verb once alt ≥ 0.9 × target.
  * `follow` re-issue lives in the adapter as a repeating task; `stop()` calls
    `adapter.cancel_tasks(asset)` for every scoped asset BEFORE `adapter.hold(asset)`.
  * Feed the outbound witness to `InvariantMonitor.feed("outbound", {...})`.
"""

from .confirm_rule import evaluate, is_confirm_text, normalize
from .core import LIVE_STATES, TERMINAL_STATES, SafetyConfig, SafetyCore
from .gate import GateConfig
from .monitor import InvariantMonitor
from .ports import AssetPort, Clock, Draft, WorldView

__all__ = ["SafetyCore", "SafetyConfig", "GateConfig", "InvariantMonitor", "AssetPort",
           "WorldView", "Clock", "Draft", "LIVE_STATES", "TERMINAL_STATES", "evaluate",
           "is_confirm_text", "normalize"]
