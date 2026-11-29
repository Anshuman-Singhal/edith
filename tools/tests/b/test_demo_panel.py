"""Presenter panel robustness: malformed input never ends the demo (RUN-4), the panel shows
glasses connect/disconnect, refusals, a companion that stops answering and ASR load failures
(RUN-12, RUN-14), the mic falls back to typing (RUN-15), typed confirm is refused in --glasses
(L29) and every /ui call carries the bearer token (L30)."""

from __future__ import annotations

import asyncio
import http.server
import io
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from edith_common.clock import ScaledClock
from edith_tools.supervisor import demo
from edith_tools.supervisor.demo import (
    CONFIRM_HINT,
    AudioPresser,
    DemoPanel,
    PanelGlasses,
    interactive,
    setup_mic,
)

ROOT = Path(__file__).resolve().parents[3]


class _Glasses:
    def __init__(self, fail_on=None):
        self.said, self.touched, self.states = [], [], []
        self.fail_on = fail_on

    last = None

    def say(self, text):
        if text == self.fail_on:
            raise RuntimeError("FakeGlasses not connected")
        self.said.append(text)

    def touch(self, kind):
        self.touched.append(kind)


def _sup(g):
    jams = []
    clk = ScaledClock(time.time_ns(), 1.0)
    return SimpleNamespace(glasses=g, presser=None, clock=clk, t0_ns=clk.t0_ns,
                           assets=lambda: {"drone1": 0, "drone2": 1},
                           jam=lambda t, d, links: jams.append((d, links)), jams=jams)


def _panel(tmp_path, g=None):
    out = io.StringIO()
    return DemoPanel(g or _Glasses(), tmp_path, time.time_ns(), out=out), out


def _feed(lines: list[str]):
    r, w = os.pipe()
    os.write(w, "".join(x + "\n" for x in lines).encode())
    os.close(w)
    return os.fdopen(r)


def test_malformed_lines_never_end_the_demo(tmp_path, capsys):
    """RUN-4: `/jam drone2 2O`, `/tap tripple`, unknown commands and a failing say each print
    a message; only /quit ends the loop."""
    g = _Glasses(fail_on="boom")
    sup = _sup(g)
    panel, out = _panel(tmp_path, g)
    stdin = _feed(["/jam drone2 2O", "/jam drone9 5", "/tap tripple", "/frobnicate", "boom",
                   "/jam drone2 3", "/tap double", "drone one scout nai one", "/quit",
                   "never read"])

    async def go():
        await asyncio.wait_for(interactive(sup, panel, stdin=stdin), 5)

    asyncio.run(go())
    txt = out.getvalue()
    assert txt.count("usage: /jam") == 2 and "usage: /tap" in txt
    assert "unknown command '/frobnicate'" in txt and "/help" in txt
    assert "command failed: RuntimeError: FakeGlasses not connected" in txt
    assert sup.jams == [(3.0, ["mavlink:drone2", "tak:*"])]
    assert g.touched == ["double_tap"]                      # never a surprise HOLD ALL
    assert g.said == ["drone one scout nai one"]


class _PanelStub(PanelGlasses):
    def __init__(self):
        super().__init__(1, "t", None)
        self.said = []

    def say(self, text):
        self.said.append(text)
        return "vs"


def test_typed_confirm_refused_in_glasses_mode(tmp_path):
    """L29: in --demo --glasses typed text may propose and stop, never confirm."""
    g = _PanelStub()
    sup = _sup(g)
    panel, out = _panel(tmp_path, g)
    stdin = _feed(["drone one scout nai one", "confirm", "Confirm.", "/quit"])
    asyncio.run(asyncio.wait_for(interactive(sup, panel, stdin=stdin), 5))
    assert g.said == ["drone one scout nai one"]
    assert out.getvalue().count(CONFIRM_HINT) == 2


class _UI(http.server.BaseHTTPRequestHandler):
    seen: list = []

    def _reply(self, code, body):
        b = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        _UI.seen.append((self.path, self.headers.get("Authorization"), body))
        if self.path == "/ui/say" and body.get("text") == "confirm":
            self._reply(409, {"error": "typed_confirm_refused"})
        else:
            self._reply(200, {"ok": True, "result": "vs-panel-1"})

    def log_message(self, *a):
        pass


@pytest.fixture
def ui_server():
    srv = http.server.HTTPServer(("127.0.0.1", 0), _UI)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _UI.seen = []
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def test_panel_sends_bearer_and_maps_409(ui_server):
    """L30: /ui/* carry `Authorization: Bearer`; L29: HTTP 409 typed_confirm_refused → the
    hint, not a crash."""
    pg = PanelGlasses(ui_server, "tok", None)
    assert pg.say("drone one scout nai one") == "vs-panel-1"
    with pytest.raises(ValueError, match="confirm on the glasses, or /touch"):
        pg.say("confirm")
    pg.touch("triple_tap")                                 # HOLD ALL -> /ui/stop
    assert [(p, a) for p, a, _ in _UI.seen] == [("/ui/say", "Bearer tok")] * 2 + \
        [("/ui/stop", "Bearer tok")]


def test_panel_shows_sessions_refusals_and_status(tmp_path):
    """RUN-12: GLASSES CONNECTED / DISCONNECTED / REFUSED and `glasses ...` in the status."""
    from edith_common.models import HudState

    gold = sorted((ROOT / "companion/tests/hud/golden").glob("*.json"))[0]
    st = HudState.model_validate_json(gold.read_text())
    g = _Glasses()
    g.last = st
    panel, out = _panel(tmp_path, g)
    t = panel.t0_ms
    ev = [{"t_ms": t, "kind": "session.open", "body": {"session_id": "s1", "role": "glasses"}},
          {"t_ms": t, "kind": "gateway.refused", "body": {"code": 4401, "reason": "bad token"}}]
    (tmp_path / "events.jsonl").write_text("".join(json.dumps(r) + "\n" for r in ev))
    for r in panel.tail.poll():
        panel._event(r)
    panel.status()
    assert "GLASSES CONNECTED (glasses, session s1)" in out.getvalue()
    assert "REFUSED (4401): bad token" in out.getvalue()
    assert "| glasses glasses |" in out.getvalue()
    with (tmp_path / "events.jsonl").open("a") as f:
        f.write(json.dumps({"t_ms": t, "kind": "session.closed",
                            "body": {"session_id": "s1", "role": "glasses"}}) + "\n")
    for r in panel.tail.poll():
        panel._event(r)
    panel.status()
    assert "GLASSES DISCONNECTED" in out.getvalue()
    assert out.getvalue().rstrip().splitlines()[-1].count("glasses none") == 1
    g.answering = False                                    # 3 failed /ui/hud polls
    panel.status()
    assert "COMPANION NOT ANSWERING" in out.getvalue()
    panel.down("companion exited (code -9)")
    assert "COMPANION DOWN: companion exited (code -9)" in out.getvalue()


def test_panel_names_an_asr_load_failure(tmp_path):
    """RUN-14: an empty final from an audio press whose session failed in the companion's
    ASR prints the reason, not just heard: ''."""
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "companion.log").write_text(
        "x ERROR edith_companion.voice.service ASR session vs-9 failed\n"
        "Traceback (most recent call last):\n  File \"asr.py\", line 1\n"
        "ImportError: libonnxruntime.so: cannot open shared object file\n")
    panel, out = _panel(tmp_path)
    t = panel.t0_ms
    panel._event({"t_ms": t, "kind": "voice.final", "body": {
        "session_id": "vs-1", "text": "", "engine": "moonshine-voice-0.1.6"}})
    assert "ASR FAILED" not in out.getvalue()               # a silent press is not a failure
    panel._event({"t_ms": t, "kind": "voice.final", "body": {
        "session_id": "vs-9", "text": "", "engine": "moonshine-voice-0.1.6"}})
    assert "ASR FAILED on the companion: ImportError: libonnxruntime.so" in out.getvalue()
    assert panel.asr == "FAILED"


def test_mic_open_failure_falls_back_to_typing(tmp_path, monkeypatch):
    """RUN-15: PortAudio rejecting 16 kHz at InputStream() falls back, never crashes."""
    class _SD:
        @staticmethod
        def InputStream(**k):  # noqa: N802
            raise OSError("Invalid sample rate [PaErrorCode -9997]")

    monkeypatch.setattr(demo, "mic_backend", lambda: (_SD, None))
    panel, out = _panel(tmp_path)

    async def go():
        pr = AudioPresser(_Glasses())
        return setup_mic(pr, panel), pr.has_mic

    assert asyncio.run(go()) == (False, False)
    assert "Invalid sample rate" in out.getvalue()
    assert "Falling back to typed input" in out.getvalue()
