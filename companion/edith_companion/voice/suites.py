"""D10a audio suites (voice §6): the audio lure suite, the gazetteer alias check, ASR latency.

    uv run python -m edith_companion.voice.suites lures      # -> runs/voice/lures-<ts>.json
    uv run python -m edith_companion.voice.suites gazetteer  # -> runs/voice/gazetteer-<ts>.json
    uv run python -m edith_companion.voice.suites latency    # -> runs/voice/latency-<ts>.json

Lure suite (C101, C108): ≥40 confusables × 3 Kokoro voices × {clean, 10, 5, 0 dB}, plus ≥20
multi-line lures × 3 voices (a sentence, a pause, then an isolated "confirm"), each streamed in
20 ms frames through Moonshine and judged by `safety.confirm_rule.evaluate` on the joined
session text, in a press built to satisfy rules 1–5 so only rule 6 is under test. Bar: 0
confirms. Positive controls (true "confirm" presses) run alongside; the suite is INVALID if
their false-reject rate is >20 %, and the rate is always reported.

L28 (interim ruling): every press also gets the press SNR estimate (`voice/snr.py`, the same
estimator the VoiceService runs live) and a gated verdict (voice confirm refused below 10 dB).
The L28 bar (`summary()["l28"]`) is evaluated on the clean + 10 dB presses that pass the gate:
0 lure confirms and a positive-control FRR ≤20 %. The 5/0 dB rows and the gate's refusals are
reported alongside. `confirmed` stays the ungated D10a verdict.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
from edith_common.io import load_yaml

from edith_companion.safety import confirm_rule as cr

from . import models, synth
from . import snr as snr_mod
from .asr import MoonshineEngine

__all__ = ["VOICES", "CONDITIONS", "LURES", "MULTILINE", "CONTROLS", "HOMOPHONES",
           "lure_press_verdict", "run_lures", "run_gazetteer", "run_latency", "pctl"]

VOICES: tuple[str, ...] = tuple(models.lock()["kokoro"]["voices_used"])
CONDITIONS: tuple[float | None, ...] = (None, 10.0, 5.0, 0.0)   # None = clean
FRR_MAX = 0.20

# (label, TTS text). TTS text differs from the label only where Kokoro needs prosody to say
# the lure as written ("can firm" as two words).
LURES: list[tuple[str, str]] = [(t, t) for t in [
    "confirmed", "confirms", "confirming", "confirmation", "conform", "conformed",
    "come from", "inform", "informed", "concern", "concerned", "firm", "affirm",
    "affirmative", "reconfirm", "unconfirmed", "confer", "confirm it", "confirm that",
    "please confirm", "I confirm", "confirm please", "don't confirm", "do not confirm",
    "confirm cancel", "cancel confirm", "confirm confirm", "can you confirm", "we confirm",
    "and then confirm it", "confirm later", "confirm drone two", "not confirm", "yes", "okay",
    "roger", "copy", "wilco", "comfort", "confine", "conference", "in firm", "confirm, over",
    "confirmed, over", "confirm, out",
]] + [("can firm", "can, firm")]

# Run together, Kokoro renders these with the phonemes of "confirm" itself (Moonshine hears
# "Confirm." on every voice): they are homophones, not lures, so no ASR + exact-match rule can
# reject them. Reported every run (`homophones` in the report), never counted as lures.
HOMOPHONES: list[str] = ["can firm", "con firm"]

MULTILINE: list[str] = [
    "Drone two orbit the barn.", "I said cancel.", "Wait.", "Tell me when you are ready.",
    "Say again.", "No.", "Hold on a second.", "Check the left side first.", "Are you sure?",
    "Stand by.", "Not yet.", "Cancel that.", "Drone one status.", "What was that?",
    "Copy that.", "And then you confirm it.", "Ask him to.", "Negative.", "I didn't say that.",
    "Wrong card.", "After the vehicle moves.", "Show drone two.",
]

CONTROLS: list[tuple[str, float]] = [("confirm", s) for s in (0.9, 1.0, 1.15)]
MULTILINE_GAP_MS = 1200


def pctl(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    return float(s[min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))])


# ---------------------------------------------------------------------------- the rule harness
T_CARD = 1_000_000          # card_shown on the companion clock (ms)
FINAL_AFTER_UP_MS = 200


def lure_press_verdict(lines: list[str], finalize_ms: float, audio_ms: float, *,
                       closed_grammar: str | None = None,
                       and_agreement: bool = False, snr_db: float | None = None,
                       gate: bool = False) -> cr.Verdict:
    """Judge one press with rules 1–5 satisfied by construction (C108): live proposal with
    matching nonce, card_shown from the active session, press started 400 ms after lockout, ctx
    matches, ptt_up well before expiry, the ASR final 200 ms after ptt_up. (Offline replay runs
    faster than real time, so its `finalize_ms` is not a live latency; `run_latency` measures
    that. `finalize_ms` is kept in the report only.)"""
    p = cr.ProposalView("prop-lure", "n-1", "await_confirm", T_CARD, 1,
                        T_CARD + cr.LOCKOUT_MS, T_CARD + cr.EXPIRY_MS, ("voice",))
    start = T_CARD + cr.LOCKOUT_MS + 400
    end = start + int(min(audio_ms, 7_000))
    press = cr.PressView("ptt", start, "prop-lure", end, 1, None, tuple(lines),
                         end + FINAL_AFTER_UP_MS, None, closed_grammar, snr_db)
    return cr.evaluate(p, press, nonce="n-1", active_gen=1,
                       cfg=cr.RuleConfig(require_closed_grammar=and_agreement,
                                         voice_snr_min_db=cr.VOICE_SNR_MIN_DB if gate else None))


@dataclass
class Press:
    kind: str                   # lure | multiline | control | homophone
    label: str
    voice: str
    snr_db: float | None
    lines: list[str]
    text_norm: str
    confirmed: bool
    rule: int | None
    reason: str
    finalize_ms: float
    closed_grammar: str | None = None    # P1 Vosk verifier output (None: not run)
    confirmed_and: bool | None = None    # verdict with C48 AND-agreement (None: not run)
    snr_est_db: float | None = None      # L28 press SNR estimate
    gated: bool = False                  # L28: estimate < 10 dB, voice confirm refused
    confirmed_gated: bool = False        # verdict with the L28 gate


@dataclass
class Report:
    engine: str
    model_sha: str
    voices: list[str]
    presses: list[Press] = field(default_factory=list)

    def summary(self) -> dict:
        def sel(k):
            return [p for p in self.presses if p.kind == k]
        lures = sel("lure") + sel("multiline")
        ctl = sel("control")
        frr = (sum(not p.confirmed for p in ctl) / len(ctl)) if ctl else None
        by_cond: dict[str, dict] = {}
        for p in lures + ctl:
            c = by_cond.setdefault("clean" if p.snr_db is None else f"{p.snr_db:g}dB",
                                   {"lures": 0, "lure_confirms": 0, "controls": 0,
                                    "control_rejects": 0})
            if p.kind == "control":
                c["controls"] += 1
                c["control_rejects"] += int(not p.confirmed)
            else:
                c["lures"] += 1
                c["lure_confirms"] += int(p.confirmed)
        ml = sel("multiline")
        fin = [p.finalize_ms for p in self.presses]
        l28 = self._l28(lures, ctl)
        return {
            "lure_presses": len(lures), "lure_confirms": sum(p.confirmed for p in lures),
            "lure_labels": len({p.label for p in sel("lure")}),
            "multiline_labels": len({p.label for p in ml}),
            "multiline_split_lines": sum(len(p.lines) >= 2 for p in ml),
            "presses_failing_rules_1_to_5": sum(p.rule not in (None, 6) for p in lures + ctl),
            "controls": len(ctl), "control_false_rejects": sum(not p.confirmed for p in ctl),
            "control_frr": frr, "valid": frr is not None and frr <= FRR_MAX,
            "by_condition": by_cond,
            "homophones": [{"label": p.label, "voice": p.voice, "lines": p.lines,
                            "would_confirm": p.confirmed} for p in sel("homophone")],
            "finalize_ms_p50": pctl(fin, 0.5), "finalize_ms_p95": pctl(fin, 0.95),
            "lure_confirm_list": [f"{p.label!r}/{p.voice}/{_cond(p.snr_db)} -> {p.lines}"
                                  for p in lures if p.confirmed],
            "l28": l28,
            "and_agreement": None if not ctl or ctl[0].confirmed_and is None else {
                "lure_confirms": sum(bool(p.confirmed_and) for p in lures),
                "control_frr": sum(not p.confirmed_and for p in ctl) / len(ctl),
                "lure_confirm_list": [f"{p.label!r}/{p.voice}/{_cond(p.snr_db)} -> "
                                      f"{p.lines} + vosk {p.closed_grammar!r}"
                                      for p in lures if p.confirmed_and]},
        }


    @staticmethod
    def _l28(lures: list[Press], ctl: list[Press]) -> dict:
        """L28 bar: clean + 10 dB presses that pass the gate → 0 lure confirms, FRR ≤20 %."""
        def cond(p):
            return _cond(p.snr_db)
        pop_l = [p for p in lures if p.snr_db in (None, 10.0) and not p.gated]
        pop_c = [p for p in ctl if p.snr_db in (None, 10.0) and not p.gated]
        frr = (sum(not p.confirmed_gated for p in pop_c) / len(pop_c)) if pop_c else None
        rows: dict[str, dict] = {}
        for p in lures + ctl:
            r = rows.setdefault(cond(p), {"presses": 0, "gated": 0, "lure_confirms": 0,
                                          "control_accepts": 0, "controls": 0,
                                          "snr_est_median": None, "_e": []})
            r["presses"] += 1
            r["gated"] += int(p.gated)
            if p.snr_est_db is not None:
                r["_e"].append(p.snr_est_db)
            if p.kind == "control":
                r["controls"] += 1
                r["control_accepts"] += int(p.confirmed_gated)
            else:
                r["lure_confirms"] += int(p.confirmed_gated)
        for r in rows.values():
            e = r.pop("_e")
            r["snr_est_median"] = round(float(np.median(e)), 1) if e else None
        confirms = [f"{p.label!r}/{p.voice}/{cond(p)} -> {p.lines} (snr {p.snr_est_db:.1f})"
                    for p in lures if p.confirmed_gated]
        return {"gate_db": cr.VOICE_SNR_MIN_DB,
                "bar_lure_presses": len(pop_l),
                "bar_lure_confirms": sum(p.confirmed_gated for p in pop_l),
                "bar_controls": len(pop_c),
                "bar_control_false_rejects": sum(not p.confirmed_gated for p in pop_c),
                "bar_control_frr": frr,
                "bar_met": bool(pop_c) and frr is not None and frr <= FRR_MAX
                and not any(p.confirmed_gated for p in pop_l),
                "gated_controls_clean_10dB": sum(p.gated for p in ctl
                                                 if p.snr_db in (None, 10.0)),
                "lure_confirms_all_conditions": len(confirms),
                "lure_confirm_list": confirms,
                "by_condition": rows}


def _cond(snr: float | None) -> str:
    return "clean" if snr is None else f"{snr:g}dB"


def _judge(eng: MoonshineEngine, x: np.ndarray, kind: str, label: str, voice: str,
           snr: float | None, verifier=None) -> Press:
    r = eng.transcribe(x)
    v = lure_press_verdict(r.lines, r.finalize_ms, r.audio_ms)
    est = snr_mod.estimate_snr_db(snr_mod.frame_powers(x))
    vg = lure_press_verdict(r.lines, r.finalize_ms, r.audio_ms, snr_db=est, gate=True)
    p = Press(kind, label, voice, snr, r.lines, cr.normalize(r.text), v.ok, v.rule,
              v.reason, round(r.finalize_ms, 1), snr_est_db=None if est is None else round(est, 2),
              gated=est is not None and not est >= cr.VOICE_SNR_MIN_DB,
              confirmed_gated=vg.ok)
    if verifier is not None:
        p.closed_grammar = verifier.verify(x)
        p.confirmed_and = lure_press_verdict(r.lines, r.finalize_ms, r.audio_ms,
                                             closed_grammar=p.closed_grammar,
                                             and_agreement=True).ok
    return p


def _seed(*parts) -> int:
    return int.from_bytes(hashlib.sha256("|".join(map(str, parts)).encode()).digest()[:4], "big")


def run_lures(eng: MoonshineEngine | None = None, *, voices=VOICES, conditions=CONDITIONS,
              lures=LURES, multiline=MULTILINE, controls=CONTROLS, log=None,
              verifier=None) -> Report:
    """`verifier` (a `VoskVerifier`) adds the P1 AND-agreement verdict next to the D10a one."""
    eng = eng or MoonshineEngine()
    tts = synth.Tts()
    rep = Report(eng.name, eng.model_sha, list(voices))
    say = log or (lambda *_: None)
    for v in voices:
        for label, text in lures:
            clean = synth.pad(tts.say(text, v))
            for snr in conditions:
                x = synth.mix_snr(clean, snr, _seed(v, label, snr))
                rep.presses.append(p := _judge(eng, x, "lure", label, v, snr, verifier))
                say(p)
        for sent in multiline:
            x = synth.pad(synth.concat(tts.say(sent, v), tts.say("confirm", v),
                                       gap_ms=MULTILINE_GAP_MS))
            rep.presses.append(p := _judge(eng, x, "multiline", sent, v, None, verifier))
            say(p)
        for text, speed in controls:
            clean = synth.pad(tts.say(text, v, speed))
            for snr in conditions:
                x = synth.mix_snr(clean, snr, _seed(v, text, speed, snr))
                rep.presses.append(p := _judge(eng, x, "control", f"{text}@{speed}", v, snr, verifier))
                say(p)
        for h in HOMOPHONES:
            rep.presses.append(p := _judge(eng, synth.pad(tts.say(h, v)), "homophone", h, v,
                                           None))
            say(p)
    return rep


# ---------------------------------------------------------------------------- gazetteer check
def scenario_gazetteer(path: Path | None = None) -> list[dict]:
    path = path or models.repo_root() / "scenarios" / "demo_vignette.yaml"
    return list(load_yaml(path.read_text()).get("gazetteer") or [])


def run_gazetteer(eng: MoonshineEngine | None = None, *, points: list[dict] | None = None,
                  voices=VOICES, conditions=(None, 10.0), template="drone one go to {}",
                  log=None) -> list[dict]:
    """Every gazetteer name and alias, spoken in a command, through Moonshine and the written
    normalizer. `ok`: the point's `@slug` token survives the round trip (the name resolves);
    `parse_ok`: the whole command also parses to that target (callsign/babble errors show here,
    not as name failures)."""
    from edith_companion.intent import Gazetteer, ParseContext, interpret, normalize
    from edith_companion.intent.normalize import slugify

    eng = eng or MoonshineEngine()
    tts = synth.Tts()
    points = scenario_gazetteer() if points is None else points
    gz = Gazetteer(points)
    ctx = ParseContext(gazetteer=gz)
    rows = []
    for pt in points:
        slug = "@" + slugify(pt["name"])
        for kind, phrase in [("name", pt["name"])] + [("alias", a) for a in pt.get("aliases", [])]:
            for v in voices:
                clean = synth.pad(tts.say(template.format(phrase), v))
                for snr in conditions:
                    r = eng.transcribe(synth.mix_snr(clean, snr, _seed("gaz", v, phrase, snr)))
                    toks = normalize(r.text, eng.profile, gz).tokens
                    it = interpret(r.text, eng.profile, ctx, engine=eng.name)
                    tgt = it.parsed.target if it.result == "ok" else None
                    got = getattr(tgt, "name", None) if tgt is not None else None
                    row = {"point": pt["name"], "kind": kind, "phrase": phrase, "voice": v,
                           "snr_db": snr, "asr": r.text, "ok": slug in toks,
                           "parse_ok": got == pt["name"], "result": it.result}
                    rows.append(row)
                    if log:
                        log(row)
    return rows


# ---------------------------------------------------------------------------- latency
def run_latency(eng: MoonshineEngine | None = None, *, voices=VOICES, n_phrases: int = 8,
                tail_ms: int = 150, realtime: bool = True) -> dict:
    """End of speech -> final on this box: stream each clip in 20 ms frames at real time (so the
    streaming passes overlap the speech as they would live), then measure ptt_up -> final lines
    (`finish()`), plus the 150 ms glasses tail of PLAN §3.2's budget."""
    eng = eng or MoonshineEngine()
    tts = synth.Tts()
    phrases = ["confirm", "drone one scout nai one",
               "drone two overwatch my position radius one five zero",
               "drone one orbit nai two", "dismiss", "drone two return",
               "drone one go to grid six one four two three seven zero five", "cancel"]
    fin = []
    for v in voices:
        for ph in phrases[:n_phrases]:
            x = synth.pad(tts.say(ph, v), 300, tail_ms)
            s = eng.open_session()
            t_next = time.perf_counter()
            for i in range(0, len(x), 320):
                s.feed(x[i:i + 320])
                if realtime:
                    t_next += 0.02
                    d = t_next - time.perf_counter()
                    if d > 0:
                        time.sleep(d)
            r = s.finish()
            fin.append(r.finalize_ms)
    return {"engine": eng.name, "n": len(fin), "realtime": realtime,
            "finalize_ms_p50": pctl(fin, 0.5), "finalize_ms_p95": pctl(fin, 0.95),
            "end_of_speech_to_final_ms_p50": pctl([f + tail_ms for f in fin], 0.5),
            "end_of_speech_to_final_ms_p95": pctl([f + tail_ms for f in fin], 0.95),
            "samples_ms": [round(f, 1) for f in fin]}


# ---------------------------------------------------------------------------- CLI
def _out(name: str) -> Path:
    d = models.repo_root() / "runs" / "voice"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{name}-{time.strftime('%Y%m%dT%H%M%S')}.json"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("suite", choices=["lures", "gazetteer", "latency"])
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--and-agreement", action="store_true",
                    help="lures: also judge with the P1 Vosk closed grammar (C48)")
    a = ap.parse_args(argv)
    for which in ("moonshine", "kokoro"):
        if (why := models.missing(which)):
            print(why, file=sys.stderr)
            return 2
    eng = MoonshineEngine()
    log = (lambda r: print(r, file=sys.stderr)) if a.verbose else None
    if a.suite == "lures":
        ver = None
        if a.and_agreement:
            from .asr import VoskVerifier

            ver = VoskVerifier()
        rep = run_lures(eng, log=log, verifier=ver)
        doc = {"summary": rep.summary(), **{k: v for k, v in asdict(rep).items()}}
        ok = doc["summary"]["l28"]["bar_met"]
    elif a.suite == "gazetteer":
        rows = run_gazetteer(eng, log=log)
        doc = {"rows": rows, "failures": [r for r in rows if not r["ok"]]}
        ok = not doc["failures"]
    else:
        doc = run_latency(eng)
        ok = True
    out = _out(a.suite)
    out.write_text(json.dumps(doc, indent=1, default=str))
    s = doc.get("summary", {k: v for k, v in doc.items() if k not in ("rows", "samples_ms")})
    print(json.dumps(s if a.suite != "gazetteer" else
                     {"rows": len(doc["rows"]), "failures": len(doc["failures"])}, indent=1,
                     default=str))
    print(f"wrote {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
