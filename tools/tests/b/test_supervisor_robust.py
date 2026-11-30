"""`edith up` robustness: ports, run dirs, stale companions, scenario profiles, tokens, signals,
a companion that dies mid-run (runtime review RUN-3/5/6/8/9/10/11/20, STK-2, L30)."""

from __future__ import annotations

import asyncio
import http.server
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import yaml
from edith_common.ports import port, random_base
from edith_tools.supervisor import Refusal, Supervisor, build_parser, main, validate

ROOT = Path(__file__).resolve().parents[3]


def v(*argv):
    return validate(build_parser().parse_args(list(argv)))


def _arg(argv: list[str], flag: str, n: int = 1) -> list[str]:
    i = argv.index(flag)
    return argv[i + 1:i + 1 + n]


# ------------------------------------------------------------------ flags
@pytest.mark.parametrize("argv, match", [
    (["--port-base", "50000"], "out of range"),          # RUN-5: 18088 + 50000 > 65535
    (["--port-base", "-1"], "out of range"),
    (["--glasses", "10.0.0.5"], "--demo --glasses"),     # RUN-10: --glasses needs --demo
    (["--headless", "--script"], "demo options"),
])
def test_refused_flags(argv, match):
    with pytest.raises(Refusal, match=match):
        v(*argv)


def test_bad_env_port_base_refused(monkeypatch, capsys):
    monkeypatch.setenv("EDITH_PORT_BASE", "55000")
    assert main(["--headless", "--dry-run"]) == 2
    assert "out of range" in capsys.readouterr().err


def test_every_run_has_a_fresh_token_written_600_and_redacted(tmp_path, capsys):
    """L30: a random token per run unless --token; runs/<ts>/token is 0600; the manifest
    never carries it."""
    assert main(["--headless", "--dry-run", "--run-dir", str(tmp_path / "a")]) == 0
    assert main(["--headless", "--dry-run", "--run-dir", str(tmp_path / "b")]) == 0
    toks = [(tmp_path / d / "token").read_text().strip() for d in "ab"]
    assert toks[0] != toks[1] and len(toks[0]) >= 16
    assert stat.S_IMODE((tmp_path / "a" / "token").stat().st_mode) == 0o600
    man = (tmp_path / "a" / "supervisor.json").read_text()
    assert toks[0] not in man
    sup = Supervisor(v("--headless", "--token", "T0K", "--run-dir", str(tmp_path / "c")))
    assert sup.env()["EDITH_TOKEN"] == "T0K" and "T0K" in sup.plan()[-1].argv


def test_scenario_profile_spawn_origin_reach_mock_and_companion(tmp_path, monkeypatch):
    """RUN-11 / STK-2: demo_live's COM_DL_LOSS_T 8 (profile default 20), its spawn points,
    origin and seed reach every Mock and the companion's link-loss config."""
    from edith_companion.__main__ import build_config, parse_args
    from edith_sim.mock import udp
    from edith_sim.scenario.model import load_scenario

    sc = load_scenario(ROOT / "scenarios/demo_live.yaml")
    sup = Supervisor(v("--headless", "--scenario", str(ROOT / "scenarios/demo_live.yaml"),
                       "--detector", "gt", "--run-dir", str(tmp_path)))
    sup.procs = sup.plan()
    sup.write_manifest()
    prof = yaml.safe_load((tmp_path / "profile.yaml").read_text())
    assert prof["COM_DL_LOSS_T"] == 8
    mocks = {p.name: p.argv for p in sup.procs if p.name.startswith("mock_")}
    assert set(mocks) == {f"mock_{a.id}" for a in sc.assets}

    built = []

    class _NoNet:
        def __init__(self, vehicle, *a, **k):
            built.append(vehicle)

        def run(self, duration_s=None):
            pass

    monkeypatch.setattr(udp, "UdpMock", _NoNet)
    for a in sc.assets:
        argv = mocks[f"mock_{a.id}"]
        assert _arg(argv, "--spawn", 2) == [str(a.spawn.e), str(a.spawn.n)]
        assert _arg(argv, "--seed") == [str(sc.seed)]
        assert udp.main(argv[argv.index("edith_sim.mock") + 1:]) == 0
        veh = built[-1]
        assert veh.p["COM_DL_LOSS_T"] == 8.0 and veh.instance == a.instance
        assert (veh.origin.lat, veh.origin.lon) == (sc.origin.lat, sc.origin.lon)
        assert veh.home == (a.spawn.e, a.spawn.n)
    comp = sup.procs[[p.name for p in sup.procs].index("companion")].argv
    cfg = build_config(parse_args(comp[comp.index("edith_companion") + 1:]))
    assert cfg.com_dl_loss_t == 8.0
    assert {x for i, x in enumerate(comp) if comp[i - 1] == "--asset"} == \
        {f"{a.id}={a.instance}" for a in sc.assets}


def test_n_assets_must_agree_with_scenario():
    with pytest.raises(Refusal, match="disagrees"):
        Supervisor(v("--headless", "--scenario", "scenarios/demo_vignette.yaml",
                     "--n-assets", "3"))


def test_emulator_is_a_process(tmp_path):
    """RUN-10: --emulator starts the desktop HUD emulator against this run's WS."""
    sup = Supervisor(v("--emulator", "mono", "--port-base", "300", "--run-dir", str(tmp_path)))
    emu = sup.plan()[-1]
    assert emu.name == "emulator" and "--mono" in emu.argv
    assert f"ws://127.0.0.1:{port('ws', 0, 300)}/v1/ws" in emu.argv
    assert "--token" not in emu.argv                     # EDITH_TOKEN env, not argv
    sup = Supervisor(v("--demo", "--emulator", "mono", "--port-base", "300",
                       "--run-dir", str(tmp_path / "d")))
    comp = next(p for p in sup.plan() if p.name == "companion").argv
    env = sup.env()
    assert "--config" not in comp and "--allow-text-injection" not in comp   # loopback only
    assert env["EDITH_LOCAL_SAY"] == "1" and env["EDITH_ASR"] == os.environ.get("EDITH_ASR", "off")


# ------------------------------------------------------------------ preflight
def test_reused_run_dir_refused_and_untouched(tmp_path, capsys):
    """RUN-9: a run dir that already holds a run is refused before anything is written."""
    (tmp_path / "events.jsonl").write_text('{"kind": "old"}\n')
    a = v("--headless", "--duration", "1", "--run-dir", str(tmp_path),
          "--port-base", str(random_base()))
    assert Supervisor(a).run() == 2
    assert "refusing to reuse run dir" in capsys.readouterr().err
    assert sorted(p.name for p in tmp_path.iterdir()) == ["events.jsonl"]


def test_default_run_dirs_never_collide(tmp_path):
    a = Supervisor(v("--headless", "--dry-run"), root=tmp_path)
    a.run_dir.mkdir(parents=True)
    b = Supervisor(v("--headless", "--dry-run"), root=tmp_path)
    assert a.run_dir != b.run_dir


def test_stray_listener_on_our_port_refused(tmp_path, capsys):
    """RUN-6: anything already on this run's WS port → a clear refusal, nothing started."""
    base = random_base()
    with socket.socket() as s:
        s.bind(("127.0.0.1", port("ws", 0, base)))
        s.listen()
        a = v("--headless", "--duration", "1", "--run-dir", str(tmp_path / "r"),
              "--port-base", str(base))
        assert Supervisor(a).run() == 2
    err = capsys.readouterr().err
    assert f"tcp/{port('ws', 0, base)} (ws)" in err and "--port-base" in err
    assert not (tmp_path / "r").exists()


def test_px4_run_refused_but_dry_run_plans(tmp_path, capsys):
    reg = tmp_path / "reg.json"
    reg.write_text(json.dumps({"endpoints": [{"host": "127.0.0.1", "port": 14580,
                                              "pid": os.getpid()}]}))
    a = validate(build_parser().parse_args(["--assets", "px4", "--px4-endpoint",
                                            "127.0.0.1:14580", "--run-dir",
                                            str(tmp_path / "r")]), reg)
    assert Supervisor(a).run() == 2
    assert "not wired yet" in capsys.readouterr().err


def test_wait_healthy_refuses_a_stale_companion(tmp_path):
    """RUN-6: an old companion answering /healthz for another run dir is not 'healthy'."""
    base = random_base()

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            b = json.dumps({"ok": True, "run_dir": "runs/OLD-RUN"}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b)

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", port("http", 0, base)), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        sup = Supervisor(v("--headless", "--run-dir", str(tmp_path), "--port-base", str(base)))
        with pytest.raises(RuntimeError, match="another companion"):
            sup.wait_healthy(3.0)
    finally:
        srv.shutdown()
        srv.server_close()


# ------------------------------------------------------------------ signals and exit codes
def _stubbed(tmp_path, body):
    sup = Supervisor(v("--headless", "--scenario", "scenarios/demo_vignette.yaml",
                       "--run-dir", str(tmp_path), "--port-base", str(random_base())))
    sup.start = lambda: None
    sup.wait_healthy = lambda: {"ok": True}
    sup.stop = lambda: {}
    sup._cpu_sampler = lambda: (lambda: {"peak": 0.0, "p95": 0.0, "n": 0})
    sup.run_scenario = body
    return sup


def test_ctrl_c_headless_is_not_ok(tmp_path):
    """RUN-20: an interrupted headless run exits non-zero with error 'interrupted'."""
    async def body():
        raise KeyboardInterrupt

    assert _stubbed(tmp_path, body).run() == 1
    s = json.loads((tmp_path / "summary.json").read_text())
    assert s["ok"] is False and s["error"].startswith("interrupted")


def test_sigterm_stops_cleanly(tmp_path):
    """RUN-8: SIGTERM is handled like Ctrl-C (stop() runs, summary.json is written)."""
    stopped = []

    async def body():
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.sleep(5)

    sup = _stubbed(tmp_path, body)
    sup.stop = lambda: stopped.append(1) or {}
    t = time.monotonic()
    assert sup.run() == 1 and time.monotonic() - t < 3
    assert stopped and "SIGTERM" in json.loads((tmp_path / "summary.json").read_text())["error"]
    assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="PR_SET_PDEATHSIG is Linux")
def test_children_die_with_a_killed_supervisor():
    """RUN-8: even SIGKILL of the supervisor takes its children down (no orphans on ports)."""
    code = ("import subprocess, time; from edith_tools.supervisor import _die_with_parent; "
            "p = subprocess.Popen(['sleep', '60'], preexec_fn=_die_with_parent); "
            "print(p.pid, flush=True); time.sleep(60)")
    parent = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    child = int(parent.stdout.readline())
    parent.kill()
    parent.wait()
    for _ in range(40):
        try:
            st = Path(f"/proc/{child}/status").read_text()
        except FileNotFoundError:
            break
        if "\nState:\tZ" in st:
            break
        time.sleep(0.05)
    else:
        os.kill(child, signal.SIGKILL)
        pytest.fail("child outlived its SIGKILLed parent")


@pytest.mark.integration
def test_companion_crash_mid_scenario_fails_fast(tmp_path):
    """RUN-3: the companion dies mid-scenario → run() returns 1 within 10 s with the reason
    (and the companion.log tail) in summary.json; no hang on flush, no orphans."""
    a = v("--headless", "--scenario", "scenarios/demo_vignette.yaml", "--speed", "4",
          "--tak", "off", "--detector", "off", "--run-dir", str(tmp_path),
          "--port-base", str(random_base()))
    sup = Supervisor(a, root=ROOT)
    rc: list[int] = []
    th = threading.Thread(target=lambda: rc.append(sup.run()), daemon=True)
    th.start()
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline and getattr(sup, "glasses", None) is None:
        time.sleep(0.2)
    assert getattr(sup, "glasses", None) is not None, "scenario never started"
    comp = next(p for p in sup.procs if p.name == "companion")
    t_kill = time.monotonic()
    comp.popen.kill()
    th.join(15)
    assert rc == [1] and time.monotonic() - t_kill < 10
    s = json.loads((tmp_path / "summary.json").read_text())
    assert s["ok"] is False and "companion" in s["error"]
    assert all(c is not None for c in s["exit_codes"].values())


def test_generated_tokens_are_argv_safe():
    """A generated token never starts with '-' (argparse would read it as a flag)."""
    assert all(not v("--headless").token.startswith("-") for _ in range(300))


def test_speed_above_scenario_max_speed_refused(capsys):
    """STK-12: demo_live's lint bounds are for speed 1 (max_speed: 1)."""
    assert main(["--headless", "--scenario", "scenarios/demo_live.yaml", "--speed", "4",
                 "--dry-run"]) == 2
    assert "max_speed 1" in capsys.readouterr().err
    Supervisor(v("--headless", "--scenario", "scenarios/demo_vignette.yaml", "--speed", "4"))


def test_every_child_shares_the_clock(tmp_path):
    """Every child gets both EDITH_T0_NS and EDITH_SPEED (one ScaledClock for the run), and the
    in-process relay's sim time 0 is the scenario T0 (wire log t_sim_ms = scenario time)."""
    from edith_common.clock import ENV_SPEED, ENV_T0

    sup = Supervisor(v("--headless", "--scenario", "scenarios/demo_vignette.yaml", "--speed",
                       "4", "--run-dir", str(tmp_path), "--port-base", str(random_base())))
    e = sup.env()
    assert int(e[ENV_T0]) == sup.t0_ns and float(e[ENV_SPEED]) == 4.0
    sup.procs = sup.plan()
    sup.write_manifest()
    sup.start_linkshaper()
    try:
        assert sup.relay.sim_s() < 0                     # T0 is in the future at startup
        assert abs(sup.relay.sim_s() - (sup.clock.now_ns() - sup.t0_ns) / 1e9) < 0.05
    finally:
        sup.relay.stop()


@pytest.mark.parametrize("det, comp", [("gt", "gt"), ("yolox", "yolox"), ("off", "offload")])
def test_detector_reaches_the_companion(tmp_path, det, comp):
    """PER-6: `--detector` goes through to the companion's PerceptionLoop (cfg.detector)."""
    from edith_companion.__main__ import build_config, parse_args

    sup = Supervisor(v("--headless", "--detector", det, "--run-dir", str(tmp_path)))
    argv = sup.plan()[-1].argv
    assert _arg(argv, "--detector") == [comp]
    assert build_config(parse_args(argv[argv.index("edith_companion") + 1:])).detector == comp


def test_yolox_without_the_model_is_refused_up_front(tmp_path, monkeypatch, capsys):
    from edith_tools.supervisor import YOLOX_MODEL

    monkeypatch.setattr("edith_tools.supervisor.YOLOX_MODEL", tmp_path / "missing.onnx")
    a = v("--headless", "--detector", "yolox", "--duration", "1", "--run-dir",
          str(tmp_path / "r"), "--port-base", str(random_base()))
    assert Supervisor(a).run() == 2
    assert "./edith fetch models" in capsys.readouterr().err
    assert YOLOX_MODEL.name == "yolox_tiny.onnx"


def test_healthz_timeout_is_not_called_a_port_in_use(tmp_path):
    """R2-7: TimeoutError/ConnectionError are OSErrors; they get their own message, not the
    'a port in use?' hint."""
    async def body():
        raise ConnectionRefusedError("hello refused: bad token")

    sup = _stubbed(tmp_path, body)
    assert sup.run() == 1
    err = json.loads((tmp_path / "summary.json").read_text())["error"]
    assert "bad token" in err and "port in use" not in err

    def slow():
        raise TimeoutError("companion /healthz not up in 20 s")

    (tmp_path / "b").mkdir()
    sup = _stubbed(tmp_path / "b", body)
    sup.wait_healthy = slow
    assert sup.run() == 1
    err = json.loads((tmp_path / "b" / "summary.json").read_text())["error"]
    assert "healthz not up" in err and "port in use" not in err


def test_ctrl_c_message_names_the_signal(tmp_path, capsys):
    """N7: `interrupted (SIGINT)`, never `interrupted ()`."""
    async def body():
        raise KeyboardInterrupt

    _stubbed(tmp_path, body).run()
    assert "interrupted (SIGINT); stopping" in capsys.readouterr().err


@pytest.mark.parametrize("argv, on", [
    (["--demo", "--glasses"], False),                       # B1: gt needs no pixels
    (["--demo", "--glasses", "--video", "on"], True),       # the glasses' drone inset
    (["--demo", "--glasses", "--detector", "yolox"], True),
    (["--demo"], False),
    (["--headless", "--scenario", "scenarios/demo_vignette.yaml"], False),
    (["--headless", "--scenario", "scenarios/demo_live.yaml"], True),     # video: on
    (["--headless", "--scenario", "scenarios/demo_live.yaml", "--video", "off"], False),
    (["--headless", "--scenario", "scenarios/demo_live.yaml", "--detector", "off"], False),
])
def test_video_only_when_the_run_needs_pixels(tmp_path, argv, on):
    assert Supervisor(v(*argv, "--run-dir", str(tmp_path))).video_on() is on


def test_video_off_with_yolox_refused():
    with pytest.raises(Refusal, match="yolox runs on the video"):
        v("--headless", "--detector", "yolox", "--video", "off")


def test_feeds_render_and_encode_in_a_child_process(tmp_path):
    """B1/R2-1: with the supervisor's feeds (offload=True) a frame never renders or encodes
    on the caller: even the first frames (basemap + encoder setup, ~2.5 s) return at once,
    the child does the encoding, and close() ends it."""
    import psutil
    from edith_common.clock import ScaledClock
    from edith_sim.scenario.model import load_scenario
    from edith_sim.simd.__main__ import build_feeds, world_fn
    from edith_sim.simd.geometry import Pose

    sc = load_scenario(ROOT / "scenarios" / "demo_vignette.yaml")
    feeds = build_feeds(sc, tmp_path, True, ScaledClock(time.time_ns(), 1.0), "127.0.0.1", "gt",
                        offload=True)
    world = world_fn(sc)
    me = psutil.Process()
    try:
        assert all(f.renderer is None and f.stream is None for f in feeds)   # nothing local
        pose = lambda t: Pose(t, sc.origin.lat, sc.origin.lon, sc.origin.alt_msl + 60, 60.0,  # noqa: E731
                              0.0, 0.0, 0.0)
        worst = 0.0
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline and not all(f.stats["encoded"] >= 3 for f in feeds):
            for f in feeds:
                t = time.perf_counter()
                f.step(pose, world(f.next_k / f.fps))
                worst = max(worst, time.perf_counter() - t)
            time.sleep(0.05)
        assert all(f.stats["encoded"] >= 3 for f in feeds), [f.stats for f in feeds]
        assert worst < 0.05, f"a step took {worst:.3f} s on the caller"
        assert all(f.stats["skipped"] > 0 for f in feeds)       # the busy child skips frames
        kids = me.children()
        assert len(kids) >= 2
    finally:
        for f in feeds:
            f.close()
    assert not any(k.is_running() and k.status() != psutil.STATUS_ZOMBIE for k in kids)


# A stand-in for the Kotlin emulator (no window, no Gradle): a glasses client with role
# `emulator` that emits card_shown from hud.state like the real one's draw pass.
_EMULATOR_STANDIN = """
import asyncio, os, sys
from edith_tools.fake_glasses import FakeGlasses

async def main():
    while True:
        g = FakeGlasses(sys.argv[1], os.environ["EDITH_TOKEN"], role="emulator", src="emulator-01")
        try:
            await g.connect(3.0)
        except Exception:
            await asyncio.sleep(0.3)
            continue
        while not g.closed:
            await asyncio.sleep(0.2)

asyncio.run(main())
"""


@pytest.mark.integration
def test_demo_emulator_drives_the_companion_through_the_panel(tmp_path, monkeypatch):
    """SAF-5b: with `--demo --emulator` the supervisor attaches no FakeGlasses: the panel types
    over `/ui/say` (PanelGlasses), the emulator is the only glasses session, a typed confirm is
    refused and `/touch` confirms the card the emulator showed."""
    rd, wr = os.pipe()
    monkeypatch.setattr(sys, "stdin", os.fdopen(rd, "r"))
    sup = Supervisor(v("--demo", "--emulator", "mono", "--run-dir", str(tmp_path / "r"),
                       "--port-base", str(random_base()), "--detector", "gt"))
    plan = sup.plan

    def standin_plan():
        out = plan()
        emu = next(p for p in out if p.name == "emulator")
        emu.argv = [sys.executable, "-c", _EMULATOR_STANDIN, emu.argv[emu.argv.index(
            "--connect") + 1]]
        return out
    monkeypatch.setattr(sup, "plan", standin_plan)
    ev = tmp_path / "r" / "events.jsonl"

    def rows():
        if not ev.exists():
            return []
        out = []
        for line in ev.read_text().splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            out.append({"kind": e.get("kind"), **(e.get("body") or {})})
        return out

    def until(pred, timeout):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if (hit := pred(rows())) is not None:
                return hit
            time.sleep(0.2)
        raise TimeoutError

    seen: dict = {}

    def drive():
        try:
            until(lambda r: next((x for x in r if x["kind"] == "session.open"
                                  and x.get("role") == "emulator"), None), 90)
            until(lambda r: next((x for x in r if x["kind"] == "asset.link"
                                  and x.get("asset_id") == "drone1"), None), 30)
            time.sleep(3)                                    # telemetry + home
            os.write(wr, b"drone one scout nai one\n")
            pid = until(lambda r: next((x["proposal_id"] for x in r
                                        if x["kind"] == "safety.proposal"
                                        and x.get("card_shown_ms")), None), 30)
            os.write(wr, b"confirm\n")                       # typed: refused (L29)
            time.sleep(1.5)
            seen["after_typed"] = [x["to"] for x in rows() if x["kind"] ==
                                   "safety.proposal.transition" and x["proposal_id"] == pid]
            os.write(wr, b"/touch\n")
            until(lambda r: next((x for x in r if x["kind"] == "safety.proposal.transition"
                                  and x["proposal_id"] == pid and x["to"] == "dispatched"),
                                 None), 20)
            seen["dispatched"] = True
        except Exception as e:  # noqa: BLE001 - reported below
            seen["error"] = repr(e)
        finally:
            os.write(wr, b"/quit\n")

    th = threading.Thread(target=drive, daemon=True)
    th.start()
    rc = sup.run()
    th.join(10)
    log = (tmp_path / "r" / "logs" / "companion.log").read_text()[-3000:]
    assert "error" not in seen and seen.get("dispatched"), (seen, log)
    assert "confirmed" not in seen["after_typed"], seen
    roles = [x.get("role") for x in rows() if x["kind"] == "session.open"]
    assert roles == ["emulator"], roles                      # the only glasses session
    s = json.loads((tmp_path / "r" / "summary.json").read_text())
    assert rc == 0 and s["ok"], s
