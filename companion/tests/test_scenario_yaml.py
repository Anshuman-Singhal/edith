"""The companion reads scenario YAML as YAML 1.2, like edith_sim (`on:` / `video: on` stay strings)."""

from edith_common.paths import repo_root

from edith_companion.__main__ import load_scenario_dict
from edith_companion.voice.suites import scenario_gazetteer

LIVE = repo_root() / "scenarios" / "demo_live.yaml"


def test_companion_scenario_loader_keeps_yaml12_strings():
    sc = load_scenario_dict(str(LIVE))
    assert sc["video"] == "on"          # YAML 1.1 safe_load made this True
    assert True not in sc               # no `on:` key turned into a bool


def test_voice_suites_gazetteer_uses_the_same_loader():
    assert scenario_gazetteer(LIVE) == load_scenario_dict(str(LIVE)).get("gazetteer")
