"""`./edith up --demo --mic|--wav|--glasses` (presenter paths; docs/walkthroughs/companion-and-demo.md)."""

from __future__ import annotations

import asyncio
import json
import time
import urllib.error
import urllib.request

import numpy as np
import pytest
from edith_common.ports import port, random_base
from edith_tools.supervisor import Refusal, Supervisor, build_parser, validate
from edith_tools.supervisor.demo import (
    CONFIRM_HINT,
    AudioPresser,
    PanelGlasses,
    _command,
    glasses_banner,
    lan_ip,
    touch_confirm,
)


class _Out:
    """A DemoPanel stand-in that records what the presenter would see."""

    def __init__(self):
        self.lines: list[str] = []

    def p(self, s=""):
        self.lines.append(s)

    def text(self):
        return "\n".join(self.lines)


def v(*argv):
    return validate(build_parser().parse_args(list(argv)))


# ------------------------------------------------------------------ flags
def test_demo_glasses_flags():
    a = v("--demo", "--glasses")
    assert a.demo_glasses and not a.headless and not a.allow_text_injection
    assert a.speed == 1.0 and a.glasses == "lan" and a.token and a.token != "edith-dev"
    assert v("--demo", "--glasses", "--token", "T").token == "T"
    a, b = v("--demo"), v("--demo")
    assert a.token != b.token and len(a.token) >= 16 and "edith-dev" not in (a.token, b.token)
    assert not a.demo_glasses


@pytest.mark.parametrize("extra", [["--script"], ["--mic"], ["--wav", "x.wav"],
                                   ["--headless"], ["--emulator", "sbs"], ["--speed", "2"]])
def test_demo_glasses_refusals(extra):
    with pytest.raises(Refusal):
        v("--demo", "--glasses", *extra)


def test_mic_wav_need_demo(tmp_path):
    with pytest.raises(Refusal):
        v("--headless", "--mic")
    w1, w2 = tmp_path / "a.wav", tmp_path / "b.wav"
    w1.write_bytes(b"")
    w2.write_bytes(b"")
    a = v("--demo", "--mic", "--wav", str(w1), "--wav", str(w2))
    assert a.headless and a.mic and a.wav == [str(w1), str(w2)]


def test_missing_wav_refused_up_front(tmp_path, capsys):
    """N11: a missing --wav is refused before anything starts, --dry-run included."""
    with pytest.raises(Refusal, match="--wav .*missing.wav: no such file"):
        v("--demo", "--wav", str(tmp_path / "missing.wav"))
    from edith_tools.supervisor import main

    assert main(["--demo", "--dry-run", "--wav", str(tmp_path / "missing.wav"),
                 "--run-dir", str(tmp_path / "r")]) == 2
    assert "no such file" in capsys.readouterr().err


def test_env_and_plan(tmp_path, monkeypatch):
    monkeypatch.delenv("EDITH_ASR", raising=False)
    monkeypatch.setenv("EDITH_LOCAL_SAY", "1")           # never inherited
    sup = Supervisor(v("--demo", "--mic", "--run-dir", str(tmp_path / "a")))
    e = sup.env()
    assert e["EDITH_ASR"] == "preload" and "EDITH_LOCAL_SAY" not in e
    sup = Supervisor(v("--demo", "--glasses", "--run-dir", str(tmp_path / "g")))
    sup.procs = sup.plan()
    sup.write_manifest()
    comp = sup.procs[-1].argv
    assert "--allow-text-injection" not in comp and "--config" in comp
    assert (tmp_path / "g" / "companion.yaml").read_text().strip() == "host: 0.0.0.0"
    assert sup.env()["EDITH_LOCAL_SAY"] == "1"
    assert "EDITH_LOCAL_SAY" not in Supervisor(v("--headless", "--run-dir",
                                                 str(tmp_path / "h"))).env()


def test_banner_has_adb_line():
    b = glasses_banner("192.168.1.20", 7400, "tok123", adb=("/usr/bin/adb", True))
    assert ("adb shell am start -n edith.glasses/edith.app.HudActivity --es ws "
            "ws://192.168.1.20:7400/v1/ws --es token tok123") in b
    assert isinstance(lan_ip(), str) and lan_ip().count(".") == 3


def test_banner_bringup_line_has_ip_port_token_and_adb_hint():
    """F4: bringup.sh gets this run's IP, port and token (it finds adb itself); with adb off
    PATH the raw line uses the SDK's adb; N12: every LAN address is listed."""
    b = glasses_banner(["10.0.0.5", "192.168.1.20"], 7500, "tok", adb=("/sdk/pt/adb", False))
    lines = b.splitlines()
    bring = next(i for i, ln in enumerate(lines) if "tools/bringup.sh" in ln)
    raw = next(i for i, ln in enumerate(lines) if "shell am start" in ln)
    assert "tools/bringup.sh --hud --peer-ip 10.0.0.5 --port 7500 --token tok" in lines[bring]
    assert bring < raw and "/sdk/pt/adb shell am start" in lines[raw]
    assert "ws://10.0.0.5:7500/v1/ws" in lines[raw]
    assert "adb is not on PATH; found /sdk/pt/adb" in b
    assert "other addresses: 192.168.1.20" in b
    assert "adb not found" in glasses_banner("10.0.0.5", 7400, "t", adb=(None, False))


# ------------------------------------------------------------------ audio press framing
class _G:
    """FakeGlasses' public send API (REPO-13)."""

    def __init__(self):
        from edith_common.clock import ScaledClock

        self.log: list = []
        self.clock = ScaledClock(time.time_ns(), 1.0)

    async def send_binary(self, b):
        from edith_common import binframe

        h, p = binframe.unpack(b)
        self.log.append(("bin", h["seq"], h["preroll"], len(p)))

    def enqueue(self, t, body):
        self.log.append((t, body.get("kind") or body.get("trigger")))

    async def flush(self, timeout_s=5.0):
        pass

    def ctx(self):
        return {"proposal_id": "p1"}


def test_audio_press_framing():
    g = _G()
    asyncio.run(AudioPresser(g).press_pcm(np.zeros(16000 // 2, np.float32)))
    kinds = [x[0] if x[0] != "input.event" else x[1] for x in g.log]
    assert kinds[:2] == ["ptt_down", "voice.session.start"]
    assert kinds[-2:] == ["ptt_up", "voice.session.stop"]
    b = [x for x in g.log if x[0] == "bin"]
    assert len(b) == 25 and all(x[3] == 640 for x in b)
    assert [x[2] for x in b[:15]] == [True] * 15 and not any(x[2] for x in b[15:])
    assert [x[1] for x in b] == sorted(x[1] for x in b)


# ------------------------------------------------------------------ real-glasses path
def _metrics(http: int) -> str:
    with urllib.request.urlopen(f"http://127.0.0.1:{http}/metrics", timeout=3) as r:
        return r.read().decode()


def _ev(run_dir, kind):
    p = run_dir / "events.jsonl"
    out = []
    for ln in (p.read_text().splitlines() if p.exists() else []):
        e = json.loads(ln)
        if e["kind"] == kind:
            out.append(e.get("body", e))
    return out


@pytest.mark.integration
def test_demo_glasses_hud_card_and_panel(tmp_path, monkeypatch):
    """A `glasses` client is accepted, receives the read-back card in `hud.state` for a typed
    panel command, acks it, and a typed `confirm` dispatches. `voice.text` over the WS from the
    glasses is ignored (no injection over the WS); the panel is loopback + token only."""
    from edith_companion.voice.replay import ReplayClient

    monkeypatch.setenv("EDITH_ASR", "off")
    base = random_base()
    a = v("--demo", "--glasses", "--n-assets", "2", "--tak", "off", "--detector", "off",
          "--run-dir", str(tmp_path), "--port-base", str(base))
    sup = Supervisor(a)
    sup.start()
    http = port("http", 0, base)
    try:
        sup.wait_healthy(30.0)
        panel = PanelGlasses(http, a.token, sup.clock)

        async def go():
            async with ReplayClient(f"ws://127.0.0.1:{port('ws', 0, base)}/v1/ws",
                                    token=a.token, role="glasses") as g:
                await g.wait_for(lambda e: e.type == "hud.state" and len(e.body.assets) == 2
                                 and all(x.link == "ok" for x in e.body.assets), 30.0)
                await panel.connect()
                # WS voice.text from the glasses is NOT injection: ignored by the gateway
                await g.input("ptt_down", held_ms=300, ctx={})
                await g.send("voice.session.start", {"session_id": "vs-ws", "trigger": "text"})
                await g.send("voice.text", {"session_id": "vs-ws", "text": "drone two return"})
                await g.input("ptt_up")
                await asyncio.sleep(0.3)
                mark = len(g.received)
                sid = await asyncio.get_running_loop().run_in_executor(
                    None, panel.say, "drone one scout nai one")
                env = await g.wait_for(lambda e: e.type == "hud.state"
                                       and e.body.proposal is not None, 5.0, mark)
                card = env.body.proposal
                await g.hud_event("card_shown", card.proposal_id)
                await asyncio.sleep(1.2)
                # L29: the panel never types "confirm" in --glasses; /touch is its confirm
                sup.glasses = panel
                await _command(sup, out, "confirm", None)
                assert CONFIRM_HINT in out.text()
                await asyncio.sleep(1.2)          # a 1.2 s hold must start after the lockout
                out.lines.append(await asyncio.get_running_loop().run_in_executor(
                    None, touch_confirm, sup))
                await asyncio.sleep(0.5)
                mirror = panel.last
                await panel.close()
                return sid, card, mirror

        out = _Out()
        sid, card, mirror = asyncio.run(go())
        assert out.lines[-1] == "touch confirm accepted", out.lines
        m = _metrics(http)
        with pytest.raises(urllib.error.HTTPError) as bad:
            urllib.request.urlopen(urllib.request.Request(
                f"http://127.0.0.1:{http}/ui/say", method="POST",
                data=json.dumps({"token": "wrong", "text": "confirm"}).encode(),
                headers={"Authorization": "Bearer wrong",
                         "Content-Type": "application/json"}), timeout=3)
        assert bad.value.code == 401
    finally:
        sup.stop()
    assert sid.startswith("vs-panel-")
    assert any("NAI 1" in r for r in card.rows), card.rows
    assert "edith_gateway_voice_text_ignored 1" in m
    sessions = [e for e in _ev(tmp_path, "session.open")]
    assert any(s["role"] == "glasses" for s in sessions)
    confs = _ev(tmp_path, "safety.confirmation")
    assert len(confs) == 1 and confs[0]["proposal_id"] == card.proposal_id
    assert confs[0]["method"] == "touch_companion"
    assert mirror is not None
    props = _ev(tmp_path, "safety.proposal")
    assert {p["asset_id"] for p in props} == {"drone1"}          # the WS voice.text did nothing


@pytest.mark.integration
@pytest.mark.needs_data
def test_headless_demo_wav_press_reaches_moonshine(tmp_path, monkeypatch):
    """`--demo --wav`'s AudioPresser over FakeGlasses → gateway → VoiceService → Moonshine."""
    from edith_companion.voice import models, synth
    from edith_tools.fake_glasses import FakeGlasses

    if (why := models.missing("moonshine")) or (why := models.missing("kokoro")):
        pytest.skip(why)
    wav = tmp_path / "confirm.wav"
    synth.write_wav(wav, synth.pad(synth.Tts().say("confirm", "af_heart")))
    monkeypatch.setenv("EDITH_ASR", "preload")
    base = random_base()
    a = v("--headless", "--n-assets", "1", "--tak", "off", "--run-dir", str(tmp_path / "run"),
          "--port-base", str(base))
    sup = Supervisor(a, root=models.repo_root())
    sup.start()
    try:
        sup.wait_healthy(30.0)

        async def go():
            fg = FakeGlasses(f"ws://127.0.0.1:{port('ws', 0, base)}/v1/ws", a.token,
                             clock=sup.clock)
            await fg.connect(5.0)
            sid = await AudioPresser(fg).press_wav(wav)
            for _ in range(40):
                if any(f["session_id"] == sid for f in _ev(tmp_path / "run", "voice.final")):
                    break
                await asyncio.sleep(0.25)
            await fg.close()
            return sid

        sid = asyncio.run(go())
    finally:
        sup.stop()
    fin = [f for f in _ev(tmp_path / "run", "voice.final") if f["session_id"] == sid]
    assert fin and fin[0]["engine"].startswith("moonshine") and fin[0]["snr_db"] >= 40
    assert fin[0]["text"].strip(" .").lower() == "confirm"
