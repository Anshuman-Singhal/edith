"""The presentation path stays live with video on (B1, R2-1).

- `--demo --glasses --video on` with a simulated glasses client: every `/status` the presenter
  types in the first 20 s of the run is answered within 200 ms, and a typed proposal plus
  `/touch` dispatches (simd renders and encodes off the supervisor's loop).
- A `video: on` headless run keeps its FakeGlasses session through 20 s of scenario time and
  really streams video (before B1/R2-1 the WS heartbeat closed it ~3 s after T0).
"""

from __future__ import annotations

import json
import os
import time

import pytest
from edith_common.ports import port, random_base

from up_driver import Glasses, Up

LATENCY_S = 0.2


@pytest.mark.e2e
def test_demo_glasses_panel_stays_responsive_with_video_on(tmp_path):
    base, tok = random_base(), "e2e-demo-glasses-token"
    up = Up(["--demo", "--glasses", "--video", "on", "--token", tok, "--port-base", str(base),
             "--run-dir", str(tmp_path)], env=dict(os.environ))
    glasses = None
    try:
        assert up.wait(r"say>", 60), up.text()
        glasses = Glasses(f"ws://127.0.0.1:{port('ws', 0, base)}/v1/ws", tok)
        assert up.wait(r"GLASSES CONNECTED \(glasses", 10), up.text()
        lat: list[tuple[float, float]] = []
        t_say = t_touch = None
        while time.monotonic() - up.t0 < 20.0:
            sent = up.send("/status")
            got = up.wait(r"\[status\]", 5.0, after=sent)
            lat.append((round(sent - up.t0, 1), round((got or sent + 5.0) - sent, 3)))
            if t_say is None and time.monotonic() - up.t0 > 9.0:   # around T0, where B1 hit
                t_say = up.send("drone one scout nai one")
            elif t_touch is None and t_say and up.wait(r"await_confirm", 0, after=t_say):
                t_touch = up.send("/touch")
            time.sleep(0.25)
        worst = max(lat, key=lambda x: x[1])
        assert worst[1] < LATENCY_S, f"panel input latency {worst[1]} s at t={worst[0]} s: {lat}"
        assert t_touch, up.text()
        assert up.wait(r"touch confirm accepted", 5, after=t_touch), up.text()
        assert up.wait(r"confirmed -> dispatched", 5, after=t_touch), up.text()
        assert (tmp_path / "sdp").is_dir()                    # video really was on
    finally:
        if glasses is not None:
            glasses.close()
        rc = up.stop()
    assert rc == 0, up.text()[-3000:]


@pytest.mark.e2e
def test_video_on_headless_run_keeps_its_fake_glasses(tmp_path):
    up = Up(["--headless", "--scenario", "scenarios/demo_live.yaml", "--duration", "20",
             "--port-base", str(random_base()), "--run-dir", str(tmp_path)],
            env=dict(os.environ))
    rc = up.stop(timeout=120)
    s = json.loads((tmp_path / "summary.json").read_text())
    assert "error" not in s, s.get("error")
    assert "scenario" in s, up.text()[-3000:]
    video = s["scenario"]["video"]
    assert set(video) == {"drone1", "drone2"} and all(v["encoded"] > 50 for v in video.values()), \
        video
    assert rc in (0, 1), up.text()[-3000:]          # 1: expects after t=20 s never ran
    assert "events fired" in up.text()                # the headless progress tick (N10)
