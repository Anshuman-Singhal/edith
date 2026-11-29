"""D6: the headless vignette end to end (PLAN §5.3 D6): exit 0 in <5 min wall with every expect
passing and peak CPU <170%."""

from __future__ import annotations

import json
import os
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
    rc = subprocess.run(
        [sys.executable, "-m", "edith_tools.cli", "up", "--headless", "--scenario",
         "scenarios/demo_vignette.yaml", "--assets", "mock", "--detector", "gt", "--speed", "4",
         "--run-dir", str(tmp_path)], cwd=ROOT, env=env, timeout=330).returncode
    wall = time.monotonic() - t0
    s = json.loads((tmp_path / "summary.json").read_text())
    failed = [r for r in s.get("expects", {}).get("results", []) if not r["ok"]]
    assert not failed, "\n".join(f"{r['i']}: {r['detail']}" for r in failed)
    assert rc == 0 and wall < 300 and s["cpu_peak_pct"] < 170
