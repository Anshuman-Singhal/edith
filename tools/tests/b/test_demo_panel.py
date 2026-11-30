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
from edith_common.ports import port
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
        elif self.path == "/ui/touch/up":
            self._reply(200, {"ok": False, "reason": "refused by the confirm rule"})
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
    assert "| glasses: connected |" in out.getvalue()          # N6: not "glasses glasses"
    with (tmp_path / "events.jsonl").open("a") as f:
        f.write(json.dumps({"t_ms": t, "kind": "session.closed",
                            "body": {"session_id": "s1", "role": "glasses"}}) + "\n")
    for r in panel.tail.poll():
        panel._event(r)
    panel.status()
    assert "GLASSES DISCONNECTED" in out.getvalue()
    assert out.getvalue().rstrip().splitlines()[-1].count("glasses: none") == 1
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


# ------------------------------------------------------------------ input (F2, F7, R2-6)
def _open_pipe():
    r, w = os.pipe()
    return os.fdopen(r), w


def test_two_lines_in_one_read_both_run_at_once(tmp_path):
    """F7/R2-6a: `/status` + `/jam drone9` in one write, pipe left open: both answer now."""
    g = _Glasses()
    sup = _sup(g)
    panel, out = _panel(tmp_path, g)
    stdin, w = _open_pipe()

    async def go():
        task = asyncio.create_task(interactive(sup, panel, stdin=stdin))
        await asyncio.sleep(0.1)
        os.write(w, b"/jam drone9\ndrone one hold\n")
        for _ in range(50):
            await asyncio.sleep(0.02)
            if "usage: /jam" in out.getvalue() and g.said:
                break
        seen = ("usage: /jam" in out.getvalue(), list(g.said))
        os.write(w, b"/quit\n")
        await asyncio.wait_for(task, 5)
        return seen

    assert asyncio.run(go()) == (True, ["drone one hold"])
    os.close(w)


def test_undecodable_bytes_are_a_line_not_a_traceback(tmp_path):
    """R2-6b: bad UTF-8 is replaced, the line still runs, the demo goes on."""
    g = _Glasses()
    r, w = os.pipe()
    os.write(w, b"\xff\xfe drone one hold\n/quit\n")
    os.close(w)
    panel, out = _panel(tmp_path, g)
    asyncio.run(asyncio.wait_for(interactive(_sup(g), panel, stdin=os.fdopen(r)), 5))
    assert g.said == ["\ufffd\ufffd drone one hold"]


def test_tty_panel_output_never_splits_the_typing(tmp_path):
    """F2: in a terminal a panel line arriving mid-typing clears the input line, prints above
    it and redraws `say> ` + what was typed; the typed line arrives whole; the terminal mode
    is restored."""
    import termios

    m, sl = os.openpty()
    before = termios.tcgetattr(sl)
    g = _Glasses()
    panel, out = _panel(tmp_path, g)
    stdin = os.fdopen(sl)

    async def go():
        rd = demo.LineReader(stdin, out, tty=True)
        assert rd.start(asyncio.get_running_loop())
        assert not termios.tcgetattr(sl)[3] & termios.ICANON          # cbreak while reading
        panel.line = rd
        rd.set_prompt("say> ")
        os.write(m, b"dron")
        await asyncio.sleep(0.1)
        panel.p("  t=   1.0s  proposal drone1: proposed -> await_confirm (lockout ended)")
        os.write(m, b"e onx\x7fe\r")
        line = await asyncio.wait_for(rd.q.get(), 2)
        rd.close()
        return line

    assert asyncio.run(go()) == "drone one"
    txt = out.getvalue()
    assert ("\r\x1b[2K  t=   1.0s  proposal drone1: proposed -> await_confirm (lockout ended)"
            "\nsay> dron") in txt
    assert termios.tcgetattr(sl)[3] == before[3]
    os.close(m)
    stdin.close()


def test_status_and_stop_answer_while_a_touch_holds(tmp_path, monkeypatch):
    """B1: /status and /stop never wait behind the 1.2 s /touch hold; typed lines keep their
    order behind it."""
    def slow_touch(sup, hold_ms=1200, glasses_connected=True):
        time.sleep(1.0)
        return "touch confirm accepted"

    monkeypatch.setattr(demo, "touch_confirm", slow_touch)
    g = _Glasses()
    panel, out = _panel(tmp_path, g)
    stdin = _feed(["/touch", "drone one hold", "/status", "/stop", "/quit"])
    asyncio.run(asyncio.wait_for(interactive(_sup(g), panel, stdin=stdin), 5))
    txt = out.getvalue()
    assert g.touched == ["triple_tap"] and g.said == ["drone one hold"]
    assert txt.index("[status]") < txt.index("touch confirm accepted")


def test_no_glasses_connected_says_so_up_front(tmp_path, ui_server):
    """F3: --glasses with no glasses: typed lines warn first (and still go: a stop must), and a
    refused /touch gives the reason."""
    from edith_common.models import HudState

    gold = sorted((ROOT / "companion/tests/hud/golden").glob("*.json"))
    st = next(HudState.model_validate_json(f.read_text()) for f in gold
              if HudState.model_validate_json(f.read_text()).proposal is not None)
    pg = PanelGlasses(ui_server, "tok", None)
    pg.states.append(st)
    sup = _sup(pg)
    sup.base, sup.args = ui_server - port("http", 0, 0), SimpleNamespace(token="tok")
    panel, out = _panel(tmp_path, pg)
    stdin = _feed(["drone one scout nai one", "/touch", "/quit"])
    asyncio.run(asyncio.wait_for(interactive(sup, panel, stdin=stdin), 10))
    txt = out.getvalue()
    assert txt.index(demo.NO_GLASSES) < txt.index(">> touch refused")
    assert f">> touch refused: {demo.NO_GLASSES}" in txt
    assert ("/ui/say", "Bearer tok") in [(p, a) for p, a, _ in _UI.seen]


def test_glasses_mode_wav_and_ptt_messages(tmp_path):
    """N5: /wav with --glasses says why it is not there; N4: /ptt after a failed --mic says the
    mic is unavailable, not 'run with --mic'."""
    g = _PanelStub()
    panel, out = _panel(tmp_path, g)
    asyncio.run(asyncio.wait_for(interactive(_sup(g), panel, stdin=_feed(
        ["/wav x.wav", "/quit"])), 5))
    assert "/wav is not available with --glasses" in out.getvalue()
    g2 = _Glasses()
    sup = _sup(g2)
    sup.presser, sup.args = AudioPresser(g2), SimpleNamespace(mic=True)
    panel, out = _panel(tmp_path, g2)
    asyncio.run(asyncio.wait_for(interactive(sup, panel, stdin=_feed(["/ptt", "/quit"])), 5))
    assert "mic unavailable (see above)" in out.getvalue()
    assert "sudo apt install libportaudio2" in demo.mic_install_hint(
        "OSError: PortAudio library not found")


def test_panel_wording_for_presenters(tmp_path):
    """N1 expiry reason, N2 `setup` instead of negative t and no empty status line, N3 heard
    before what it caused, N8 no raw MAV_CMD id."""
    from edith_common.models import HudState

    g = _Glasses()
    panel, out = _panel(tmp_path, g)
    gold = sorted((ROOT / "companion/tests/hud/golden").glob("*.json"))[0]
    st = HudState.model_validate_json(gold.read_text())
    g.last = st.model_copy(update={"assets": []})
    panel.status()
    assert "[status]" not in out.getvalue()                  # N2: nothing known yet
    t = panel.t0_ms
    recs = [{"t_ms": t - 7000, "kind": "tak.link", "body": {"state": "ok"}},
            {"t_ms": t + 1000, "kind": "safety.proposal.transition", "body": {
                "asset_id": "drone1", "from": None, "to": "proposed", "reason": "created"}},
            {"t_ms": t + 1000, "kind": "voice.final", "body": {"text": "drone one hold",
                                                               "engine": "text"}},
            {"t_ms": t + 11000, "kind": "safety.proposal.transition", "body": {
                "asset_id": "drone1", "from": "await_confirm", "to": "expired",
                "reason": "ptt_up not received in time"}}]
    (tmp_path / "events.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))

    async def one_poll():
        task = asyncio.create_task(panel.run())
        await asyncio.sleep(0.1)
        task.cancel()

    asyncio.run(one_poll())
    txt = out.getvalue()
    assert "t= setup   TAK link ok" in txt and "t=  -7" not in txt
    assert txt.index("heard: 'drone one hold'") < txt.index("-> proposed (created)")
    assert "-> expired (not confirmed in time)" in txt
    assert demo._NO_ACK.sub("no ACK (link?)", "D2 HOLD FAILED · no COMMAND_ACK for 176") == \
        "D2 HOLD FAILED · no ACK (link?)"
