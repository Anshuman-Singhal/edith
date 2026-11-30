"""`./edith stop` (SAF-11): HOLD ALL over `POST /ui/stop` on a running companion, any mode,
with the token read from `runs/<ts>/token`."""

from __future__ import annotations

import asyncio
import json
import time

from edith_common.clock import ScaledClock
from edith_common.ports import port, random_base
from edith_companion.__main__ import Companion
from edith_companion.config import CompanionConfig
from edith_tools.cli.main import main as edith


def _run(tmp_path, monkeypatch, argv_fn, *, supervisor_json=False):
    monkeypatch.setenv("EDITH_ASR", "off")
    monkeypatch.delenv("EDITH_TOKEN", raising=False)
    base = random_base()
    cfg = CompanionConfig(ws_port=port("ws", 0, base), http_port=port("http", 0, base),
                          run_dir=tmp_path, perception=False, tak="off", hud="real")
    comp = Companion(cfg, clock=ScaledClock(time.time_ns(), 1.0))
    if supervisor_json:
        (tmp_path / "supervisor.json").write_text(json.dumps({"port_base": base}))
    stops = []
    comp.bus.subscribe("safety.safety_stop", lambda _t, m: stops.append(m))

    async def go():
        await comp.start()
        try:
            return await asyncio.get_running_loop().run_in_executor(
                None, edith, argv_fn(base, cfg))
        finally:
            await comp.stop()

    return asyncio.run(asyncio.wait_for(go(), 30)), stops


def test_stop_reads_the_token_from_the_run_dir(tmp_path, monkeypatch, capsys):
    rc, stops = _run(tmp_path, monkeypatch, lambda b, c: ["stop", "--run-dir", str(tmp_path)],
                     supervisor_json=True)
    assert rc == 0 and len(stops) == 1 and stops[0].source == "companion"
    assert "HOLD ALL sent" in capsys.readouterr().out


def test_stop_with_an_explicit_token_and_base(tmp_path, monkeypatch):
    rc, stops = _run(tmp_path, monkeypatch,
                     lambda b, c: ["stop", "--port-base", str(b), "--token", c.token])
    assert rc == 0 and len(stops) == 1


def test_stop_with_a_wrong_token_is_refused(tmp_path, monkeypatch, capsys):
    rc, stops = _run(tmp_path, monkeypatch,
                     lambda b, c: ["stop", "--port-base", str(b), "--token", "wrong-token"])
    assert rc == 1 and stops == [] and "NOT SENT (401" in capsys.readouterr().err


def test_stop_without_a_companion_says_so(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("EDITH_TOKEN", raising=False)
    rc = edith(["stop", "--port-base", str(random_base()), "--token", "t"])
    assert rc == 1 and "no companion answering" in capsys.readouterr().err
    assert edith(["stop", "--run-dir", str(tmp_path)]) == 2          # no token file
