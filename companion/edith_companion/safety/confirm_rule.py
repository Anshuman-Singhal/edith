"""The confirm predicate (voice spec §5, C48, C85, C101). This module is its ONLY home.

Every press method (temple PTT, BT PTT, headless text `say`, two-finger hold, `/ui/touch`) is
judged by `evaluate()`. Nothing else in the repo may decide that a Confirmation is valid.

Rules (a Confirmation is valid only if all hold):
  1. proposal live (`await_confirm`), proposal_id and nonce match;
  2. `hud.event{card_shown, ref=proposal_id}` received from the active glasses session;
  3. press not in lockout: `est_start >= lockout_until_ms`, with
     `est_start = t_recv − held_ms − rtt/2` (ptt / bt_ptt / text), `t_recv − duration_ms − rtt/2`
     (two_finger_hold), or the raw DOWN on the companion clock (touch_companion);
  4. press context: `ctx.proposal_id == proposal_id` (a press with no ctx fails);
  5. in time: the press end is received `<= expires_ms`; the ASR final may arrive up to
     `FINAL_GRACE_MS` after the end;
  6. method: voice → the joined session text normalizes to exactly `confirm` (no stemming; a
     confidence threshold only when configured AND the engine gives one; optional closed-grammar
     AND-agreement); and (L28) the press SNR estimate, when the press carried audio, is
     >= `VOICE_SNR_MIN_DB` (else TOO LOUD: confirm by touch); touch_temple → `temple_enabled` and `duration_ms >= 1000`; touch_companion →
     hold >= 1000 ms;
  7. (gate re-check before dispatch — done by the caller, `gate.check`).
"""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = [
    "CONFIRM_WORD", "FINAL_GRACE_MS", "LOCKOUT_MS", "EXPIRY_MS", "TWO_FINGER_MIN_MS",
    "TOUCH_COMPANION_MIN_MS", "VOICE_METHODS", "VOICE_SNR_MIN_DB", "TOO_LOUD", "DECOYS",
    "SUBMIT_REASONS", "PressView", "ProposalView", "RuleConfig", "Verdict", "normalize",
    "join_session", "is_confirm_text", "press_aborted", "est_start_ms", "evaluate",
]

CONFIRM_WORD = "confirm"
LOCKOUT_MS = 600          # after card_shown (C06)
EXPIRY_MS = 10_000        # after card_shown (C06)
FINAL_GRACE_MS = 1_500    # ASR final after the press end (C109)
TWO_FINGER_MIN_MS = 1_000
TOUCH_COMPANION_MIN_MS = 1_000
VOICE_SNR_MIN_DB = 10.0   # L28: voice confirm refused below this press SNR estimate
TOO_LOUD = "too loud"     # Verdict.reason prefix of the L28 refusal (the core toasts it)
# Phrases the confirm rule must reject (C48 decoys + L28). Exact match already rejects them; the
# list is pinned so tests and the P1 closed grammar (`voice/models.lock.yaml`) stay in step.
DECOYS = ("conform", "confirmed", "inform", "concern", "come from", "firm", "confer",
          "confirm over", "confirm out")
VOICE_METHODS = frozenset({"ptt", "bt_ptt", "text"})
# `voice.session.stop.reason` values that end a press normally (the utterance is submitted):
# `up` (release, or a toggle tapped off), `key_up` (BT key), `cap` (max press length), and no
# reason at all (headless/replay clients). Every other reason, known or not (second_pointer,
# slide, cancel, redown, wear, pause, link, key_lost, early_up, ...), ABORTS the press: no ASR
# result reaches the core and nothing can confirm from it (review GLS-2; hud §11.4, voice §5;
# mirrors the glasses' `InputFsm.SUBMIT_REASONS`).
SUBMIT_REASONS = frozenset({None, "", "up", "key_up", "cap"})
METHOD_CLASS = {"ptt": "voice", "bt_ptt": "voice", "text": "voice",
                "two_finger_hold": "touch_temple", "touch_companion": "touch_companion"}

_STRIP = str.maketrans("", "", ".,;:!?")


def normalize(text: str) -> str:
    """Written-profile normalization used by the rule: lower-case, strip `.,;:!?`, collapse
    whitespace. Deliberately no Unicode folding, no stemming, no fuzzy matching."""
    return " ".join(text.lower().translate(_STRIP).split())


def join_session(lines: list[str]) -> str:
    """Joined session text (C101): every ASR line of the press, in order."""
    return " ".join(s.strip() for s in lines if s and s.strip())


def is_confirm_text(text: str) -> bool:
    return normalize(text) == CONFIRM_WORD


def press_aborted(reason: str | None) -> bool:
    """True when a `voice.session.stop` with this reason aborts the press (see SUBMIT_REASONS)."""
    return reason not in SUBMIT_REASONS


def est_start_ms(t_recv_ms: int, held_ms: int, rtt_ms: float) -> int:
    """Press start on the companion clock: `t_recv − held_ms − rtt/2` (never compares clocks)."""
    return int(t_recv_ms - held_ms - rtt_ms / 2.0)


@dataclass(frozen=True)
class ProposalView:
    proposal_id: str
    nonce: str
    state: str
    card_shown_ms: int | None
    card_shown_gen: int | None   # glasses session generation the card_shown came from
    lockout_until_ms: int
    expires_ms: int
    confirm_with: tuple[str, ...]


@dataclass(frozen=True)
class PressView:
    method: str                  # ptt | bt_ptt | text | two_finger_hold | touch_companion
    est_start_ms: int
    ctx_proposal_id: str | None
    end_recv_ms: int | None      # ptt_up / bt_ptt_up / the hold event / the touch release
    glasses_gen: int | None      # None for touch_companion (companion-side press)
    duration_ms: int | None = None
    lines: tuple[str, ...] = ()  # voice: every ASR line of the press
    final_recv_ms: int | None = None
    asr_conf: float | None = None
    closed_grammar: str | None = None
    snr_db: float | None = None  # voice: press SNR estimate (None: no audio, e.g. headless text)


@dataclass(frozen=True)
class RuleConfig:
    temple_enabled: bool = False
    asr_conf_min: float | None = None      # applied only when the engine reports a confidence
    require_closed_grammar: bool = False   # P1 Vosk AND-agreement (C48)
    voice_snr_min_db: float | None = VOICE_SNR_MIN_DB   # L28 noise gate (None: off)


@dataclass(frozen=True)
class Verdict:
    ok: bool
    rule: int | None = None
    reason: str = ""
    text_norm: str | None = field(default=None)


def _no(rule: int, reason: str, text_norm: str | None = None) -> Verdict:
    return Verdict(False, rule, reason, text_norm)


def evaluate(p: ProposalView, press: PressView, *, nonce: str, active_gen: int,
             cfg: RuleConfig = RuleConfig()) -> Verdict:
    """Decide whether `press` validly confirms proposal `p` (rules 1–6)."""
    # 1
    if p.state != "await_confirm":
        return _no(1, f"proposal not live ({p.state})")
    if nonce != p.nonce:
        return _no(1, "nonce mismatch")
    # 2
    if p.card_shown_ms is None or p.card_shown_gen is None:
        return _no(2, "no card_shown")
    if p.card_shown_gen != active_gen:
        return _no(2, "card_shown from another glasses session")
    if press.glasses_gen is not None and press.glasses_gen != active_gen:
        return _no(2, "press from another glasses session")
    # 3
    if press.est_start_ms < p.lockout_until_ms:
        return _no(3, f"press started in lockout ({press.est_start_ms} < {p.lockout_until_ms})")
    # 4
    if press.ctx_proposal_id is None:
        return _no(4, "press has no ctx.proposal_id")
    if press.ctx_proposal_id != p.proposal_id:
        return _no(4, "ctx.proposal_id mismatch")
    # 5
    if press.end_recv_ms is None:
        return _no(5, "press not ended")
    if press.end_recv_ms > p.expires_ms:
        return _no(5, "press ended after expiry")
    # 6
    mclass = METHOD_CLASS.get(press.method)
    if mclass is None:
        return _no(6, f"unknown method {press.method!r}")
    if mclass not in p.confirm_with:
        return _no(6, f"{mclass} not offered on this card")
    if mclass == "voice":
        if press.final_recv_ms is None or press.final_recv_ms > press.end_recv_ms + FINAL_GRACE_MS:
            return _no(5, "ASR final outside the grace window")
        text = join_session(list(press.lines))
        tn = normalize(text)
        if tn != CONFIRM_WORD:
            return _no(6, "joined session text is not exactly 'confirm'", tn)
        if cfg.asr_conf_min is not None and press.asr_conf is not None \
                and press.asr_conf < cfg.asr_conf_min:
            return _no(6, "asr confidence below threshold", tn)
        if cfg.require_closed_grammar and press.closed_grammar != CONFIRM_WORD:
            return _no(6, "closed grammar disagrees", tn)
        if cfg.voice_snr_min_db is not None and press.snr_db is not None \
                and not press.snr_db >= cfg.voice_snr_min_db:
            return _no(6, f"{TOO_LOUD}: press SNR {press.snr_db:.1f} dB < "
                          f"{cfg.voice_snr_min_db:g} dB, confirm by touch", tn)
        return Verdict(True, None, "ok", tn)
    if mclass == "touch_temple":
        if not cfg.temple_enabled:
            return _no(6, "temple confirm disabled")
        if press.duration_ms is None or press.duration_ms < TWO_FINGER_MIN_MS:
            return _no(6, "two-finger hold shorter than 1000 ms")
        return Verdict(True, None, "ok")
    if press.duration_ms is None or press.duration_ms < TOUCH_COMPANION_MIN_MS:
        return _no(6, "companion touch hold shorter than 1000 ms")
    return Verdict(True, None, "ok")
