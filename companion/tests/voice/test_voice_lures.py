"""D10a audio lure suite (voice §6, C101, C108): Kokoro lures through Moonshine and the D3b
confirm rule on the joined session text → 0 confirms; positive-control FRR ≤20 %."""

from __future__ import annotations

import json
import time

import pytest
from edith_companion.safety import confirm_rule as cr
from edith_companion.voice import suites


def test_suite_shape():
    """The pre-registered sizes (no models needed)."""
    assert len(suites.LURES) >= 40 and len({lbl for lbl, _ in suites.LURES}) == len(suites.LURES)
    assert len(suites.MULTILINE) >= 20
    assert len(suites.VOICES) == 3 and suites.CONDITIONS == (None, 10.0, 5.0, 0.0)
    assert not any(cr.is_confirm_text(lbl) for lbl, _ in suites.LURES)
    assert all(cr.is_confirm_text(t) for t, _ in suites.CONTROLS)


def test_harness_press_satisfies_rules_1_to_5():
    assert suites.lure_press_verdict(["Confirm."], 200.0, 800.0).ok
    v = suites.lure_press_verdict(["Confirmed."], 200.0, 800.0)
    assert (v.ok, v.rule) == (False, 6)


def test_l28_bar_population():
    """L28 bar population: clean + 10 dB presses that pass the gate (no models needed)."""
    P = suites.Press
    mk = lambda kind, snr, est, ok: P(kind, "x", "v", snr, ["Confirm."], "confirm", ok, None,  # noqa: E731
                                     "", 0.0, snr_est_db=est, gated=est < 10, confirmed_gated=ok and est >= 10)
    rep = suites.Report("e", "s", ["v"], [
        mk("lure", None, 60, False), mk("lure", 10.0, 9.0, True),     # gated: not in the bar
        mk("lure", 0.0, 3.0, True), mk("control", None, 60, True), mk("control", 10.0, 11, True),
        mk("control", 10.0, 8.0, True), mk("control", 5.0, 6.0, True)])
    l28 = rep.summary()["l28"]
    assert l28["bar_lure_presses"] == 1 and l28["bar_lure_confirms"] == 0
    assert l28["bar_controls"] == 2 and l28["bar_control_frr"] == 0.0 and l28["bar_met"]
    assert l28["gated_controls_clean_10dB"] == 1
    assert l28["by_condition"]["0dB"]["gated"] == 1


# L28 (interim ruling, 2026-11-29): voice confirm is refused below a 10 dB press SNR estimate and
# the bar is evaluated on the clean + 10 dB presses that pass the gate: 0 lure confirms and a
# positive-control FRR <= 20 %. The 5/0 dB rows and the gate's refusals are reported (voice §7.2).
@pytest.mark.needs_data
@pytest.mark.slow
def test_audio_lure_suite(engine, tts, runs_dir):
    rep = suites.run_lures(engine)
    s = rep.summary()
    out = runs_dir / f"lures-{time.strftime('%Y%m%dT%H%M%S')}.json"
    out.write_text(json.dumps({"summary": s, "presses": [p.__dict__ for p in rep.presses]},
                              indent=1, default=str))
    print(json.dumps(s, indent=1, default=str))
    assert s["lure_labels"] >= 40 and s["multiline_labels"] >= 20
    assert s["lure_presses"] >= 40 * 3 * 4 + 20 * 3
    # C108: only rule 6 is under test
    assert s["presses_failing_rules_1_to_5"] == 0
    l28 = s["l28"]
    assert l28["bar_controls"] >= 9, "too few positive controls pass the gate to judge the FRR"
    assert l28["bar_control_frr"] <= suites.FRR_MAX, \
        f"L28 positive-control FRR {l28['bar_control_frr']:.0%} > 20 %: suite INVALID"
    assert l28["bar_lure_confirms"] == 0, "L28 lure confirms: " + "; ".join(
        l28["lure_confirm_list"])
