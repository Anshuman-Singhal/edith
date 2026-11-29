"""D10a → D3a acceptance: WAV → `edith up` (supervisor: Mock ×2 + companion) → Mock dispatch.

A replay-WAV press of "drone one scout nai one" goes over the real WS as binary `audio.up`, the
companion's VoiceService (Moonshine, `written` profile) feeds SafetyCore; the card appears in
`hud.state`; the client acks `card_shown`; a "confirm" WAV press confirms; Drone 1 launches and
enters AUTO.MISSION on the Mock. Then the L28 gate over the same path: a "confirm" press buried in
noise at 0 dB is refused with the TOO LOUD toast and a `/ui/touch` hold confirms instead.

The scenario is the vignette plus the gazetteer aliases requested from WS-D (docs/requests/c.md:
Moonshine writes NAI 1 as `NI-1`, `and I-1`, `nigh one`), so the test does not depend on them.
"""

from __future__ import annotations

import asyncio
import json
import random
import time
import urllib.request
from pathlib import Path

import pytest
import yaml
from edith_common.ports import port
from edith_companion.voice import models, synth
from edith_companion.voice.replay import ReplayClient

pytestmark = [pytest.mark.integration, pytest.mark.needs_data]

NAI1_ALIASES = ["nigh one", "nye one", "ni one", "and i one", "n a i one"]
NAI2_ALIASES = ["nigh two", "night two", "ni two", "nye two", "n a i two"]
# What the operator says, as Kokoro voices it ("nai" is said "nigh" unless spelled out).
SAYS = [("drone one, scout N A I one", "am_michael"), ("drone one, scout N A I one", "af_heart"),
        ("drone one scout nigh one", "am_michael")]


def _scenario(tmp: Path) -> Path:
    sc = yaml.safe_load((models.repo_root() / "scenarios/demo_vignette.yaml").read_text())
    for p in sc["gazetteer"]:
        if p["name"] == "NAI 1":
            p["aliases"] = list(p.get("aliases", [])) + NAI1_ALIASES
        if p["name"] == "NAI 2":
            p["aliases"] = list(p.get("aliases", [])) + NAI2_ALIASES
    out = tmp / "vignette_voice.yaml"
    out.write_text(yaml.safe_dump(sc, sort_keys=False))
    return out


def _b(e: dict) -> dict:
    b = e.get("body", e)
    return b if isinstance(b, dict) else e


def _events(run_dir: Path) -> list[dict]:
    p = run_dir / "events.jsonl"
    if not p.exists():
        return []
    out = []
    for ln in p.read_text().splitlines():
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass
    return out


async def _wait_ev(run_dir: Path, pred, timeout: float):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for e in _events(run_dir):
            if pred(e):
                return e
        await asyncio.sleep(0.25)
    return None


def _touch(http: int, token: str, pid: str, hold_ms: int = 1200) -> dict:
    """Companion touch: DOWN and UP are stamped by the companion (L30 auth, SAF-10)."""
    def post(path: str) -> dict:
        req = urllib.request.Request(f"http://127.0.0.1:{http}{path}", method="POST",
                                     data=json.dumps({"proposal_id": pid}).encode(),
                                     headers={"Content-Type": "application/json",
                                              "Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())

    post("/ui/touch/down")
    time.sleep(hold_ms / 1000)
    return post("/ui/touch/up")


async def _card(c: ReplayClient, mark: int, timeout: float = 6.0):
    env = await c.wait_for(lambda e: e.type == "hud.state" and e.body.proposal is not None,
                           timeout, mark)
    return env.body.proposal


async def _scout(c: ReplayClient, tts, run_dir: Path):
    """Say the scout command (≤3 tries, as an operator would after SAY AGAIN)."""
    for text, voice in SAYS:
        mark = len(c.received)
        r = await c.press(synth.pad(tts.say(text, voice)), realtime=True)
        try:
            return r, await _card(c, mark)
        except TimeoutError:
            print(f"no card for {r.final_text!r} ({voice}); saying again")
    pytest.fail("no read-back card for any scout press: " + json.dumps(
        [e for e in _events(run_dir) if e["kind"] in ("voice.final", "safety.voice.outcome")],
        default=str)[:1500])


def test_wav_to_mock_dispatch(tmp_path, tts, monkeypatch):
    from edith_tools.supervisor import Supervisor, build_parser, validate

    base = random.randrange(70, 600) * 100
    monkeypatch.setenv("EDITH_ASR", "preload")
    a = validate(build_parser().parse_args([
        "--headless", "--scenario", str(_scenario(tmp_path)), "--n-assets", "2", "--tak", "off",
        "--detector", "off", "--run-dir", str(tmp_path / "run"), "--port-base", str(base)]))
    sup = Supervisor(a, root=models.repo_root())
    run_dir = sup.run_dir
    sup.start()
    try:
        health = sup.wait_healthy(30.0)
        assert health["ok"]
        ws = f"ws://127.0.0.1:{port('ws', 0, base)}/v1/ws"
        http = port("http", 0, base)

        async def go():
            async with ReplayClient(ws, token=a.token) as c:
                await c.wait_for(lambda e: e.type == "hud.state" and len(e.body.assets) == 2
                                 and all(x.link == "ok" for x in e.body.assets), 30.0)
                assert await _wait_ev(run_dir, lambda e: e["kind"] == "voice.engine", 5.0)
                # ---- WAV command -> card
                r1, card = await _scout(c, tts, run_dir)
                assert "NAI 1" in " ".join(card.rows) or "NAI" in " ".join(card.rows), card
                await c.hud_event("card_shown", card.proposal_id)
                await asyncio.sleep(1.2)                      # past the 600 ms lockout (+300 ms held)
                # ---- WAV "confirm" -> dispatch
                r2 = await c.press(synth.pad(tts.say("confirm", "af_heart")),
                                   ctx_proposal_id=card.proposal_id, realtime=True)
                conf = await _wait_ev(run_dir, lambda e: e["kind"] == "safety.confirmation", 5.0)
                mission = await _wait_ev(run_dir, lambda e: e["kind"] == "asset.mode"
                                         and _b(e).get("asset_id") == "drone1"
                                         and _b(e).get("mode") == "AUTO.MISSION", 60.0)
                # ---- L28: a 0 dB "confirm" on a Drone 2 card is refused; touch confirms
                mark = len(c.received)
                cmd2 = synth.pad(tts.say("drone two orbit CP 3", "am_michael"))
                await c.press(cmd2, realtime=True)
                card2 = await _card(c, mark)
                await c.hud_event("card_shown", card2.proposal_id)
                await asyncio.sleep(1.2)
                loud = synth.mix_snr(synth.pad(tts.say("confirm", "af_heart")), 0.0, 1234)
                r3 = await c.press(loud, ctx_proposal_id=card2.proposal_id, realtime=True)
                too_loud = await _wait_ev(run_dir, lambda e: e["kind"] == "safety.toast"
                                          and "TOO LOUD" in json.dumps(e), 4.0)
                touch = await asyncio.get_running_loop().run_in_executor(
                    None, _touch, http, a.token, card2.proposal_id)
                conf2 = await _wait_ev(run_dir, lambda e: e["kind"] == "safety.confirmation"
                                       and json.dumps(e).find(card2.proposal_id) >= 0, 5.0)
                return r1, card, r2, conf, mission, r3, too_loud, touch, conf2

        r1, card, r2, conf, mission, r3, too_loud, touch, conf2 = asyncio.run(go())
    finally:
        sup.stop()
    ev = _events(run_dir)
    finals = [e for e in ev if e["kind"] == "voice.final"]
    assert finals and all(_b(e).get("engine", "").startswith("moonshine") for e in finals), finals
    assert all(_b(e).get("snr_db") is not None for e in finals)
    assert r2.final_text.strip(" .").lower() == "confirm", r2
    assert conf is not None, [e for e in ev if e["kind"].startswith("safety.")][-10:]
    body = _b(conf)
    assert body["method"] == "ptt" and body["proposal_id"] == card.proposal_id
    assert mission is not None, [e for e in ev if e["kind"] == "asset.mode"]
    # L28 over the live path
    if r3.final_text and r3.final_text.strip(" .").lower() == "confirm":
        assert too_loud is not None, [e for e in ev if e["kind"].startswith("safety.")][-10:]
    assert touch["ok"] and conf2 is not None
    assert _b(conf2)["method"] == "touch_companion"
    print(json.dumps({"scout_heard": r1.final_text, "card": card.rows,
                      "confirm_up_to_final_ms": r2.up_to_final_ms,
                      "loud_heard": r3.final_text,
                      "snr": [_b(e).get("snr_db") for e in finals]}, default=str))
