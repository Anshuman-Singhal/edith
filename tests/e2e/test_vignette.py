"""D6: the headless vignette end to end (PLAN §5.3 D6): exit 0 in <5 min wall with every expect
passing. Peak CPU <170% is the gate on the 2-CPU reference box only: set `EDITH_STRICT_CPU=1`
there (shared CI runners spike past it with every expect green). Everywhere, p95 CPU must stay
<190% so a runaway loop still fails (REPO-2); the peak/p95 and the loop latencies are reported
in `summary.json` and the test output."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from edith_common.ports import random_base

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.e2e
def test_demo_vignette_headless(tmp_path):
    env = dict(os.environ, EDITH_PORT_BASE=str(random_base()))
    t0 = time.monotonic()
    # own process group: on a timeout the whole tree goes, never orphans holding ports
    p = subprocess.Popen(
        [sys.executable, "-m", "edith_tools.cli", "up", "--headless", "--scenario",
         "scenarios/demo_vignette.yaml", "--assets", "mock", "--detector", "gt", "--speed", "4",
         "--run-dir", str(tmp_path)], cwd=ROOT, env=env, start_new_session=True)
    try:
        rc = p.wait(330)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGTERM)
        time.sleep(5)
        os.killpg(p.pid, signal.SIGKILL)
        raise
    wall = time.monotonic() - t0
    s = json.loads((tmp_path / "summary.json").read_text())
    failed = [r for r in s.get("expects", {}).get("results", []) if not r["ok"]]
    assert not failed, "\n".join(f"{r['i']}: {r['detail']}" for r in failed)
    print(f"wall {wall:.0f} s; CPU peak {s['cpu_peak_pct']}% p95 {s['cpu_p95_pct']}%; "
          f"latencies {s['latencies_ms']}")
    assert rc == 0 and wall < 300, s.get("error")
    assert s["latencies_ms"]["confirm_to_dispatch"]["n"] >= 2
    # a runaway loop fails anywhere (REPO-2); the tight peak gate is for the reference box
    assert s["cpu_p95_pct"] < 190, f"p95 CPU {s['cpu_p95_pct']}% (peak {s['cpu_peak_pct']}%)"
    if os.environ.get("EDITH_STRICT_CPU") == "1":
        assert s["cpu_peak_pct"] < 170, f"peak CPU {s['cpu_peak_pct']}% (p95 {s['cpu_p95_pct']}%)"
