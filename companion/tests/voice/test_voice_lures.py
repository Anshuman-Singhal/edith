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


# D10a bar NOT met on this box (2026-11-29): the suite is INVALID (positive-control FRR 42 %,
# almost all at 5/0 dB) and 3/618 lure presses confirm (confer@10 dB; "confirm, over|out"@0 dB
# with the tail masked). Kept strict so it starts failing (XPASS) the day it passes; decision
# requested in docs/requests/c.md ("D10a lure bar"). The report is written to runs/ either way.
@pytest.mark.needs_data
@pytest.mark.slow
@pytest.mark.xfail(strict=True, reason="D10a lure bar not met with Moonshine alone; see "
                   "docs/requests/c.md 'D10a lure bar'")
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
    # C108: the harness is valid only if true confirms get through
    assert s["valid"], f"positive-control FRR {s['control_frr']:.0%} > 20 %: suite INVALID"
    confirms = [p for p in rep.presses if p.kind in ("lure", "multiline") and p.confirmed]
    assert not confirms, "lure confirms: " + "; ".join(
        f"{p.label!r}/{p.voice}/{p.snr_db} -> {p.lines}" for p in confirms)
