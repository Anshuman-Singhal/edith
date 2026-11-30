"""Supervisor rules (PLAN D3a, C61, C87, C94, r4 architect nit 2) and a skeleton `up` run."""

from __future__ import annotations

import json
import os

import pytest
from edith_common.ports import random_base
from edith_tools.supervisor import Refusal, build_parser, main, validate


def v(*argv, registry=None):
    a = build_parser().parse_args(list(argv))
    return validate(a, registry) if registry else validate(a)


def test_refuses_emulator_at_speed_4(capsys):
    with pytest.raises(Refusal, match="C94"):
        v("--emulator", "sbs", "--speed", "4")
    with pytest.raises(Refusal):
        v("--glasses", "10.0.0.5", "--speed", "2")
    assert main(["--emulator", "sbs", "--speed", "4"]) == 2
    assert "refusing --emulator" in capsys.readouterr().err
    assert v("--emulator", "sbs", "--speed", "1").speed == 1.0


def test_text_injection_only_headless():
    assert v("--headless", "--speed", "4").allow_text_injection
    assert not v("--speed", "1").allow_text_injection
    with pytest.raises(Refusal, match="C87"):
        v("--headless", "--emulator", "mono")


def test_px4_forces_speed_1_and_needs_launcher_endpoint(tmp_path):
    reg = tmp_path / "px4_launcher.json"
    with pytest.raises(Refusal, match="launcher"):
        v("--assets", "px4", "--headless", registry=reg)
    with pytest.raises(Refusal, match="not a local sim endpoint"):
        v("--assets", "px4", "--px4-endpoint", "192.168.1.20:14580", registry=reg)
    with pytest.raises(Refusal, match="no sim launcher registry"):
        v("--assets", "px4", "--px4-endpoint", "127.0.0.1:14580", registry=reg)
    reg.write_text(json.dumps({"endpoints": [{"host": "127.0.0.1", "port": 14580,
                                              "pid": 2**22 + 12345}]}))
    with pytest.raises(Refusal, match="not running"):
        v("--assets", "px4", "--px4-endpoint", "127.0.0.1:14580", registry=reg)
    reg.write_text(json.dumps({"endpoints": [{"host": "127.0.0.1", "port": 14580,
                                              "pid": os.getpid()}]}))
    with pytest.raises(Refusal, match="not started by the sim launcher"):
        v("--assets", "px4", "--px4-endpoint", "127.0.0.1:14581", registry=reg)
    a = v("--assets", "px4", "--speed", "4", "--headless", "--px4-endpoint", "127.0.0.1:14580",
          registry=reg)
    assert a.speed == 1.0 and a.allow_text_injection


def test_dry_run_plan(tmp_path, capsys):
    assert main(["--headless", "--speed", "4", "--dry-run", "--run-dir", str(tmp_path)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["processes"] == ["mock_drone1", "mock_drone2", "cot_router", "companion"]
    man = json.loads((tmp_path / "supervisor.json").read_text())
    comp = man["processes"][-1]["argv"]
    assert "--allow-text-injection" in comp and man["speed"] == 4.0


@pytest.mark.integration
def test_up_skeleton_runs_healthy(tmp_path):
    from edith_tools.supervisor import Supervisor

    a = v("--headless", "--speed", "4", "--n-assets", "1", "--tak", "off", "--duration", "8",
          "--run-dir", str(tmp_path), "--port-base", str(random_base()))
    sup = Supervisor(a)
    assert sup.run() == 0, (tmp_path / "logs" / "companion.log").read_text()
    s = json.loads((tmp_path / "summary.json").read_text())
    assert s["ok"] and s["healthz"]["allow_text_injection"] is True
    assert s["healthz"]["speed"] == 4.0
    assert (tmp_path / "events.jsonl").exists()
    assert (tmp_path / "supervisor.json").exists()


def test_demo_flags_are_headless_speed_1(tmp_path, capsys):
    a = v("--demo")
    assert a.headless and a.allow_text_injection and a.speed == 1.0
    assert a.scenario.endswith("demo_vignette.yaml")



def test_emulator_is_the_only_glasses_session():
    """SAF-5b: `--demo --emulator` is the `--demo --glasses` path (PanelGlasses over loopback
    `/ui/say`, no text injection, no FakeGlasses) with the emulator as the glasses; a scripted
    run with the emulator is refused."""
    a = v("--demo", "--emulator", "sbs")
    assert a.demo_glasses and not a.headless and not a.allow_text_injection
    assert a.speed == 1.0 and a.scenario.endswith("demo_vignette.yaml") and not a.glasses
    for extra, match in [(["--script"], "presenter-driven"), (["--mic"], "presenter-driven"),
                         (["--glasses"], "two glasses sessions"),
                         (["--assets", "px4"], "--assets mock"), (["--headless"], "headless")]:
        with pytest.raises(Refusal, match=match):
            v("--demo", "--emulator", "sbs", *extra)
    with pytest.raises(Refusal, match="use --demo --emulator"):
        v("--emulator", "sbs", "--scenario", "scenarios/demo_vignette.yaml")
    assert not v("--emulator", "mono").demo_glasses          # no scenario: emulator only
