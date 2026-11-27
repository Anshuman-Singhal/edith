"""C87: the parser's output for every vignette tasking `say` equals its `cmd` (sim §5.1, §7)."""

from __future__ import annotations

import pytest
import yaml
from edith_companion.intent import Gazetteer, ParseContext, interpret
from edith_companion.intent.resolver import resolve, scenario_cmd
from intent_fixtures import FIX, REPO, resolve_ctx

SOURCES = [FIX / "scenario_fixture.yaml", REPO / "scenarios" / "demo_vignette.yaml"]


def _says(path):
    sc = yaml.safe_load(path.read_text())
    return sc, [ev for ev in sc.get("events", []) if "say" in ev]


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.name)
def test_vignette_says(path):
    if not path.exists():
        pytest.skip(f"{path.relative_to(REPO)} not authored yet (WS-D)")
    sc, says = _says(path)
    assert says
    pctx = ParseContext(gazetteer=Gazetteer.from_scenario(sc), heading_snapshot_deg=0.0)
    tasked: set[str] = set()
    n_cmd = 0
    for ev in says:
        intent = interpret(ev["say"], "spoken", pctx, engine="text")
        if "cmd" in ev:
            n_cmd += 1
            cmd = ev["cmd"]
            assert intent.result == "ok", ev
            landed = {a: a not in tasked for a in ("drone1", "drone2", "drone3", "drone4")}
            rctx = resolve_ctx(landed)
            rctx.gazetteer = pctx.gazetteer
            res = resolve(intent, rctx)
            assert res.result == "ok", ev
            assert scenario_cmd(intent, res) == cmd, ev["id"]
            tasked.add(cmd["asset"])
        elif ev["say"] in ("confirm", "dismiss", "watch", "mark"):
            assert intent.parsed.kind == "response" and intent.parsed.verb == ev["say"]
        else:  # the vignette's out-of-scope request
            assert intent.result == "rejected", ev
    assert n_cmd >= 3
