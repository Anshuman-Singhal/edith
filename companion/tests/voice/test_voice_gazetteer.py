"""D10a gazetteer check: every gazetteer name in demo_vignette.yaml survives Moonshine at clean
and 10 dB on 3 voices; every alias does too or is listed in gazetteer_known.yaml."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from edith_companion.voice import suites

KNOWN = Path(__file__).with_name("gazetteer_known.yaml")


@pytest.mark.needs_data
@pytest.mark.slow
def test_gazetteer_names_and_aliases(engine, tts, runs_dir):
    pts = suites.scenario_gazetteer()
    assert pts, "demo_vignette.yaml has no gazetteer"
    rows = suites.run_gazetteer(engine, points=pts)
    (runs_dir / "gazetteer-check.json").write_text(json.dumps(rows, indent=1))
    assert len(rows) == sum(1 + len(p.get("aliases", [])) for p in pts) * 3 * 2
    bad_names = [r for r in rows if r["kind"] == "name" and not r["ok"]]
    assert not bad_names, bad_names
    listed = {(k["point"], k["alias"])
              for k in yaml.safe_load(KNOWN.read_text())["scenarios/demo_vignette.yaml"]}
    failing = {(r["point"], r["phrase"]) for r in rows if r["kind"] == "alias" and not r["ok"]}
    assert failing <= listed, f"unlisted alias failures: {sorted(failing - listed)}"
    assert listed <= failing, f"listed aliases now pass, unlist them: {sorted(listed - failing)}"
