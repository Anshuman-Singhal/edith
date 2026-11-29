"""`edith up` supervisor skeleton (PLAN §4.3, C61, C87, C94; architect r4 nit 2).

1. Validate flags (`validate`): `--emulator`/`--glasses` refused at `--speed` ≠ 1 (glasses
   durations are wall ms, C94); `--assets px4` forces speed 1 (C61); `--allow-text-injection`
   is set only with `--headless` (C87); with `--assets px4` every vehicle endpoint must be one
   the sim launcher started (local SITL/SIH listed in the launcher registry with a live pid),
   so headless text injection can never reach a Phase 1 vehicle (r4 nit 2).
2. Export the ScaledClock env (`EDITH_T0_NS`, `EDITH_SPEED`) plus `EDITH_RUN_DIR` and
   `EDITH_PORT_BASE`.
3. Start Mock ×N (`edith_sim.mock`), the linkshaper, then the companion; logs go to
   `runs/<ts>/logs/<name>.log`.
4. Wait on the companion's `/healthz`.
5. Write `runs/<ts>/supervisor.json` and, on exit, `summary.json`.

The scenario runner, simd, gt, fake router, teammate sim and emulator arrive with D6.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from edith_common.clock import ScaledClock
from edith_common.ports import port

__all__ = ["Refusal", "build_parser", "validate", "px4_endpoint_allowed", "Supervisor", "main",
           "LAUNCHER_REGISTRY"]

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
# Written by the sim's PX4 launcher (D15) for every SITL/SIH instance it starts:
# {"endpoints": [{"host": "127.0.0.1", "port": 14580, "pid": 1234, "instance": 0}]}
LAUNCHER_REGISTRY = Path("runs") / "px4_launcher.json"


class Refusal(SystemExit):
    """A flag combination the supervisor refuses (exit code 2, message on stderr)."""

    def __init__(self, msg: str) -> None:
        super().__init__(2)
        self.msg = msg

    def __str__(self) -> str:
        return self.msg


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="edith up")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--scenario")
    ap.add_argument("--assets", choices=["mock", "px4"], default="mock")
    ap.add_argument("--n-assets", type=int, default=2)
    ap.add_argument("--detector", choices=["gt", "yolox", "off"], default="gt")
    ap.add_argument("--speed", type=float, default=None)
    ap.add_argument("--emulator", choices=["sbs", "mono"], default=None)
    ap.add_argument("--glasses", metavar="IP", nargs="?", const="lan", default=None,
                    help="real glasses on the LAN (with --demo: the presentation path; the "
                         "companion listens on every interface and prints the adb line)")
    ap.add_argument("--tak", choices=["mesh-emu", "mesh", "tcp", "off"], default="mesh-emu")
    ap.add_argument("--px4-endpoint", action="append", default=[], metavar="HOST:PORT")
    ap.add_argument("--port-base", type=int, default=None)
    ap.add_argument("--run-dir")
    ap.add_argument("--duration", type=float, default=None, help="sim seconds, then exit")
    ap.add_argument("--token", default=None, help="WS token (default edith-dev; with "
                    "--demo --glasses a fresh random token)")
    ap.add_argument("--dry-run", action="store_true", help="validate + write the plan only")
    ap.add_argument("--demo", action="store_true",
                    help="live terminal demo: type utterances, watch the panel (speed 1)")
    ap.add_argument("--script", action="store_true",
                    help="with --demo: play the scenario with narration instead of typing")
    ap.add_argument("--mic", action="store_true",
                    help="with --demo: talk through the laptop mic (Enter starts/stops a press)")
    ap.add_argument("--wav", action="append", default=[], metavar="FILE",
                    help="with --demo: inject this WAV as a PTT press at start (repeatable)")
    ap.add_argument("--t0-delay-s", type=float, default=None, help=argparse.SUPPRESS)
    return ap


def px4_endpoint_allowed(endpoint: str, registry: Path = LAUNCHER_REGISTRY) -> tuple[bool, str]:
    host, _, p = endpoint.rpartition(":")
    if host not in LOOPBACK:
        return False, f"{endpoint}: not a local sim endpoint"
    try:
        reg = json.loads(Path(registry).read_text())
    except (OSError, ValueError):
        return False, f"{endpoint}: no sim launcher registry at {registry}"
    for ep in reg.get("endpoints", []):
        if str(ep.get("port")) == p and ep.get("host", "127.0.0.1") in LOOPBACK:
            pid = int(ep.get("pid", -1))
            try:
                os.kill(pid, 0)
            except (OSError, ValueError):
                return False, f"{endpoint}: launcher pid {pid} is not running"
            return True, "ok"
    return False, f"{endpoint}: not started by the sim launcher"


def validate(a: argparse.Namespace, registry: Path = LAUNCHER_REGISTRY) -> argparse.Namespace:
    """Apply the clock/safety rules; raise `Refusal` for a refused combination."""
    a.demo_glasses = False
    if not getattr(a, "demo", False) and (getattr(a, "mic", False) or getattr(a, "wav", [])):
        raise Refusal("edith up: --mic and --wav are demo options (use --demo)")
    if getattr(a, "demo", False) and a.glasses:
        # Presentation path: real glasses on the LAN drive the HUD and talk through the
        # VoiceService; typed panel commands reach the companion only over loopback HTTP
        # (`/ui/say`, token-checked), never over the WS, so text injection stays off (C87).
        if a.script or a.mic or a.wav:
            raise Refusal("edith up: --demo --glasses takes the operator's voice from the "
                          "glasses; --script/--mic/--wav are for the headless demo")
        if a.assets != "mock" or a.emulator:
            raise Refusal("edith up: --demo --glasses runs only with --assets mock and no "
                          "emulator (typed commands must never reach a Phase 1 vehicle)")
        if a.headless:
            raise Refusal("edith up: --demo --glasses is not headless")
        a.demo_glasses = True
        a.scenario = a.scenario or "scenarios/demo_vignette.yaml"
        if a.speed is None:
            a.speed = 1.0
        if a.token is None:
            import secrets

            a.token = secrets.token_urlsafe(9)
    elif getattr(a, "demo", False):
        # The terminal demo is a headless session (no glasses; FakeGlasses types for the
        # presenter), so text injection is on and glasses/emulator are refused (C87).
        a.headless = True
        a.scenario = a.scenario or "scenarios/demo_vignette.yaml"
        if a.speed is None:
            a.speed = 1.0
    if a.token is None:
        a.token = "edith-dev"
    if a.assets == "px4":
        if a.speed not in (None, 1.0):
            print(f"edith up: --assets px4 forces --speed 1 (was {a.speed})", file=sys.stderr)
        a.speed = 1.0
        if not a.px4_endpoint:
            raise Refusal("edith up: --assets px4 needs the sim PX4 launcher (D15, approval-"
                          "gated); pass --px4-endpoint for an instance it started")
        for ep in a.px4_endpoint:
            ok, why = px4_endpoint_allowed(ep, registry)
            if not ok:
                raise Refusal(f"edith up: refusing px4 endpoint: {why} (r4 nit 2)")
    if a.speed is None:
        a.speed = 1.0
    if a.speed <= 0:
        raise Refusal("edith up: --speed must be > 0")
    if a.speed != 1.0 and (a.emulator or a.glasses):
        what = "--emulator" if a.emulator else "--glasses"
        raise Refusal(f"edith up: refusing {what} at --speed {a.speed:g}: glasses durations "
                      "are wall ms, so glasses and the emulator run only at speed 1 (C94)")
    if a.headless and (a.emulator or a.glasses):
        raise Refusal("edith up: --headless enables text injection; it cannot be combined "
                      "with glasses or the emulator (C87)")
    a.allow_text_injection = bool(a.headless)
    return a


@dataclass
class Proc:
    name: str
    argv: list[str]
    popen: subprocess.Popen | None = None
    log: Path | None = None


@dataclass
class Supervisor:
    args: argparse.Namespace
    root: Path = field(default_factory=Path.cwd)
    procs: list[Proc] = field(default_factory=list)

    def __post_init__(self) -> None:
        a = self.args
        # Scenario t = 0 at T0, placed after the startup so the first events are not missed.
        delay = getattr(a, "t0_delay_s", None)
        self.t0_ns = time.time_ns() + int((8.0 if delay is None else delay) * 1e9) \
            if a.scenario else time.time_ns()
        self.clock = ScaledClock(self.t0_ns, a.speed)
        ts = time.strftime("%Y%m%dT%H%M%S", time.gmtime(self.t0_ns / 1e9))
        self.run_dir = Path(a.run_dir) if a.run_dir else self.root / "runs" / ts
        self.base = a.port_base if a.port_base is not None else int(
            os.environ.get("EDITH_PORT_BASE", "0") or 0)
        os.environ["EDITH_PORT_BASE"] = str(self.base)  # in-process sim parts use port()

    def env(self) -> dict[str, str]:
        e = dict(os.environ)
        e.update(ScaledClock.env(self.t0_ns, self.args.speed))
        e["EDITH_RUN_DIR"] = str(self.run_dir)
        e["EDITH_PORT_BASE"] = str(self.base)
        a = self.args
        if getattr(a, "demo", False) and (getattr(a, "mic", False) or getattr(a, "wav", [])
                                          or getattr(a, "demo_glasses", False)):
            e.setdefault("EDITH_ASR", "preload")      # no model load on the first press
        e.pop("EDITH_LOCAL_SAY", None)
        if getattr(a, "demo_glasses", False):
            e["EDITH_LOCAL_SAY"] = "1"                # loopback-only /ui/say for the panel
        return e

    def plan(self) -> list[Proc]:
        a, py = self.args, sys.executable
        assets = [(f"drone{i + 1}", i) for i in range(a.n_assets)]
        out: list[Proc] = []
        if a.assets == "mock":
            for aid, i in assets:
                out.append(Proc(f"mock_{aid}", [py, "-m", "edith_sim.mock", "--instance",
                                                str(i), "--seed", str(i),
                                                "--spawn", str(8.0 * i), "0"]))
        if a.tak != "off":
            out.append(Proc("cot_router", [py, "-m", "edith_tools.cot_router", "--log",
                                           str(self.run_dir / "cot_router.jsonl"),
                                           "--port-base", str(self.base)]))
        comp = [py, "-m", "edith_companion", "--run-dir", str(self.run_dir), "--token", a.token,
                *sum((["--asset", f"{aid}={i}"] for aid, i in assets), [])]
        if a.allow_text_injection:
            comp.append("--allow-text-injection")
        if a.tak != "off":
            comp += ["--tak", a.tak]
        if a.scenario:
            comp += ["--scenario", str(a.scenario)]
        if getattr(a, "demo_glasses", False):
            cfg = self.run_dir / "companion.yaml"     # the glasses reach the laptop over Wi-Fi
            comp += ["--config", str(cfg)]
        out.append(Proc("companion", comp))
        return out

    def write_manifest(self) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "logs").mkdir(exist_ok=True)
        if getattr(self.args, "demo_glasses", False):
            (self.run_dir / "companion.yaml").write_text("host: 0.0.0.0\n")
        man = {"t0_ns": self.t0_ns, "speed": self.args.speed, "port_base": self.base,
               "args": {k: v for k, v in vars(self.args).items()},
               "processes": [{"name": p.name, "argv": p.argv} for p in self.procs]}
        (self.run_dir / "supervisor.json").write_text(json.dumps(man, indent=2, default=str))

    def assets(self) -> dict[str, int]:
        return {f"drone{i + 1}": i for i in range(self.args.n_assets)}

    def start_linkshaper(self) -> None:
        """The linkshaper runs in-process so scenario jams reach it (`LinkControl.jam`)."""
        from edith_sim.linkshaper.relay import Relay
        from edith_sim.linkshaper.shaper import Shaper, WireLog

        self.shaper = Shaper(wire_log=WireLog(self.run_dir / "mavlink_wire.jsonl"))
        self.relay = Relay(self.shaper, self.clock, self.assets(),
                           tak=self.args.tak == "mesh-emu", base=self.base)
        self.relay.start()

    def jam(self, t_s: float, duration_s: float, links: list[str]) -> None:
        import fnmatch

        from edith_sim.linkshaper.shaper import jam_windows

        self.shaper.add(*jam_windows(self.relay.sim_s(), duration_s, links))
        for aid, f in getattr(self, "feeds", {}).items():
            if any(fnmatch.fnmatchcase(f"video:{aid}", ln) for ln in links):
                f.jam(t_s, duration_s)

    def start(self) -> None:
        self.procs = self.plan()
        self.write_manifest()
        self.relay = None
        if self.args.assets == "mock":
            self.start_linkshaper()
        env = self.env()
        for p in self.procs:
            p.log = self.run_dir / "logs" / f"{p.name}.log"
            fh = p.log.open("w")
            p.popen = subprocess.Popen(p.argv, env=env, stdout=fh, stderr=subprocess.STDOUT,
                                       stdin=subprocess.DEVNULL,
                                       cwd=self.root)

    def _cpu_sampler(self):
        """Sample total CPU% (supervisor + children) every 0.5 s on a thread; call to stop."""
        import threading

        import psutil

        peak = [0.0]
        stop = threading.Event()
        procs = [psutil.Process()] + [psutil.Process(p.popen.pid) for p in self.procs
                                      if p.popen is not None]

        def run() -> None:
            for pr in procs:
                pr.cpu_percent(None)
            while not stop.wait(0.5):
                tot = 0.0
                for pr in procs:
                    try:
                        tot += pr.cpu_percent(None)
                    except psutil.Error:
                        pass
                peak[0] = max(peak[0], tot)

        th = threading.Thread(target=run, daemon=True)
        th.start()

        def done() -> float:
            stop.set()
            th.join(1.0)
            return peak[0]

        return done

    def healthz_url(self) -> str:
        return f"http://127.0.0.1:{port('http', 0, self.base)}/healthz"

    def wait_healthy(self, timeout_s: float = 20.0) -> dict:
        deadline = time.monotonic() + timeout_s
        last = None
        while time.monotonic() < deadline:
            for p in self.procs:
                if p.popen is not None and p.popen.poll() is not None:
                    raise RuntimeError(f"{p.name} exited with {p.popen.returncode}; see {p.log}")
            try:
                with urllib.request.urlopen(self.healthz_url(), timeout=1.0) as r:
                    return json.loads(r.read())
            except OSError as e:
                last = e
                time.sleep(0.2)
        raise TimeoutError(f"companion /healthz not up in {timeout_s} s ({last})")

    def stop(self) -> dict[str, int | None]:
        if getattr(self, "relay", None) is not None:
            self.relay.stop()
            self.relay = None
        for p in reversed(self.procs):
            if p.popen is not None and p.popen.poll() is None:
                p.popen.send_signal(signal.SIGTERM)
        codes: dict[str, int | None] = {}
        for p in reversed(self.procs):
            if p.popen is None:
                continue
            try:
                codes[p.name] = p.popen.wait(5)
            except subprocess.TimeoutExpired:
                p.popen.kill()
                codes[p.name] = p.popen.wait()
        return codes

    def run(self) -> int:
        self.start()
        summary: dict = {"ok": False}
        try:
            summary["healthz"] = self.wait_healthy()
            summary["ok"] = True
            print(f"edith up: healthy; run dir {self.run_dir}", flush=True)
            if self.args.scenario:
                import asyncio

                from edith_tools.supervisor.expects import evaluate_run

                cpu = self._cpu_sampler()
                summary["scenario"] = asyncio.run(self.run_scenario())
                summary["cpu_peak_pct"] = cpu()
                if self.args.demo and not self.args.script:
                    return 0
                time.sleep(1.0)  # let the last log lines land
                ex = evaluate_run(self.run_dir, self.t0_ns, summary["scenario"]["fired"],
                                  self.args.duration or self.scenario.duration_s,
                                  self.scenario.expect,
                                  getattr(self.relay, "_t0", None))
                summary["expects"] = ex
                summary["t0_ns"] = self.t0_ns
                summary["relay_t0_ns"] = getattr(self.relay, "_t0", None)
                for r in ex["results"]:
                    print(f"  expect {r['i']:2d} {'PASS' if r['ok'] else 'FAIL'}  "
                          f"{r['detail'][:150]}", flush=True)
                print(f"edith up: expects {ex['passed']} passed, {ex['failed']} failed; "
                      f"peak CPU {summary['cpu_peak_pct']:.0f}%", flush=True)
                if self.args.headless and ex["failed"]:
                    summary["ok"] = False
            elif self.args.duration is not None:
                self.clock.sleep(self.args.duration)
            else:
                while all(p.popen is None or p.popen.poll() is None for p in self.procs):
                    time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        except (RuntimeError, TimeoutError) as e:
            summary["error"] = str(e)
            print(f"edith up: {e}", file=sys.stderr)
        finally:
            summary["exit_codes"] = self.stop()
            (self.run_dir / "summary.json").write_text(json.dumps(summary, indent=2,
                                                                  default=str))
        return 0 if summary["ok"] else 1


    async def run_scenario(self) -> dict:
        """Host the WS-D ScenarioRunner with FakeGlasses on the real WS (sim §5.1, C87), the
        simd cameras + gt_detector (D7, video off for `--headless --detector gt`) and the WS-F
        teammate sim in this process; record GT (`gt_events.jsonl`) for the expect evaluator.
        Scenario time t = 0 is the exported ScaledClock T0 (set `t0_delay_s` in the future)."""
        import asyncio
        import socket

        from edith_common.geo import lla_to_enu
        from edith_common.px4.modes import mode_name
        from edith_sim.runner.runner import AlertJoin, ScenarioRunner
        from edith_sim.scenario.model import load_scenario, load_yaml
        from edith_sim.simd.__main__ import build_feeds, resolve_video, world_fn
        from edith_sim.simd.tap import MavTap
        from pymavlink.dialects.v20 import common as mavlink

        from edith_tools.fake_glasses import FakeGlasses

        sc = load_scenario(self.args.scenario)
        self.scenario = sc
        sc_dict = load_yaml(Path(self.args.scenario).read_text())
        self.presser = None
        if getattr(self.args, "demo_glasses", False):
            from edith_tools.supervisor.demo import PanelGlasses, glasses_banner, lan_ip

            fg = PanelGlasses(port("http", 0, self.base), self.args.token, self.clock)
            await fg.connect(5.0)
            ip = self.args.glasses if self.args.glasses not in (None, "lan") else lan_ip()
            print(glasses_banner(ip, port("ws", 0, self.base), self.args.token), flush=True)
        else:
            fg = FakeGlasses(f"ws://127.0.0.1:{port('ws', 0, self.base)}/v1/ws",
                             self.args.token, clock=self.clock)
            await fg.connect(5.0)
            if self.args.demo:
                from edith_tools.supervisor.demo import MIC_INSTALL, AudioPresser, mic_backend

                self.presser = AudioPresser(fg)
                if getattr(self.args, "mic", False):
                    sd, why = mic_backend()
                    if sd is None:
                        print(f"edith up: --mic: no microphone ({why}).\n  Install it with: "
                              f"{MIC_INSTALL}\n  Falling back to typed input.", flush=True)
                    else:
                        self.presser.open_mic(sd)
        self.glasses = fg
        detector = "gt" if self.args.detector == "gt" else "real"
        video = resolve_video(None, sc, self.args.headless, detector)
        feeds = build_feeds(sc, self.run_dir, video, self.clock, "127.0.0.1",
                            detector) if self.args.detector != "off" else []
        self.feeds = {f.asset.id: f for f in feeds}
        world = world_fn(sc)
        join = AlertJoin(self.run_dir / "events.jsonl",
                         [self.run_dir / f"gt_dets_{a.instance}.jsonl" for a in sc.assets])
        runner = ScenarioRunner(sc, fg, links=self, join=join, headless=self.args.headless)
        self.runner = runner
        scripted = not (self.args.demo and not self.args.script)
        panel = panel_task = inter_task = None
        if self.args.demo:
            from edith_tools.supervisor.demo import NARRATION, DemoPanel, interactive

            panel = DemoPanel(fg, self.run_dir, self.t0_ns)
            panel_task = asyncio.create_task(panel.run())
            for w in getattr(self.args, "wav", []) or []:
                try:
                    await self.presser.press_wav(w)
                    panel.p(f"  >> WAV press sent: {w}")
                except (OSError, ValueError) as e:
                    panel.p(f"  WAV press failed ({w}): {e}")
            if not scripted:
                inter_task = asyncio.create_task(interactive(self, panel))
        narrated: set[str] = set()
        assets = {a.id: a.instance for a in sc.assets}
        taps = {aid: MavTap(i, bind=False) for aid, i in assets.items()}
        socks, parsers = {}, {}
        for aid, i in assets.items():
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind(("127.0.0.1", port("truth_tap", i, self.base)))
            s.setblocking(False)
            socks[aid], parsers[aid] = s, mavlink.MAVLink(None)
        tm_task = None
        if self.args.tak == "mesh-emu" and sc_dict.get("teammates"):
            from edith_sim.teammates import TeammateSim

            tsim = TeammateSim(sc_dict, self.clock, t0_ms=self.t0_ns // 1_000_000,
                               base=self.base)
            tm_task = asyncio.create_task(tsim.run(sc.duration_s))
        gt_fh = (self.run_dir / "gt_events.jsonl").open("w", buffering=1)

        def gt(kind: str, t: float, **kw) -> None:
            gt_fh.write(json.dumps({"kind": kind, "t": round(t, 3), **kw}) + "\n")

        modes: dict[str, str] = {}
        alts: dict[str, float] = {}
        fov_since: dict[tuple[str, str], float] = {}
        origin = sc.origin.to_origin()
        dur = self.args.duration if self.args.duration is not None else sc.duration_s
        last_pose_log: dict[str, float] = {}
        try:
            while True:
                now = (self.clock.now_ns() - self.t0_ns) / 1e9
                for aid, s in socks.items():
                    while True:
                        try:
                            data = s.recv(65535)
                        except BlockingIOError:
                            break
                        taps[aid].feed(data, now)
                        for m in parsers[aid].parse_buffer(data) or []:
                            typ = m.get_type()
                            if typ == "HEARTBEAT" and m.type != 6:
                                name = mode_name(m.custom_mode)
                                if modes.get(aid) != name:
                                    modes[aid] = name
                                    gt("asset_mode", now, asset=aid, mode=name,
                                       armed=bool(m.base_mode & 128))
                                    if now >= 0 and scripted:
                                        runner.on_gt("asset_mode", asset=aid, mode=name)
                            elif typ == "GLOBAL_POSITION_INT":
                                alts[aid] = m.relative_alt / 1000.0
                                if now - last_pose_log.get(aid, -1e9) >= 1.0:
                                    last_pose_log[aid] = now
                                    gt("pose", now, asset=aid, lat=m.lat / 1e7, lon=m.lon / 1e7,
                                       alt_agl=alts[aid], mode=modes.get(aid))
                if now < 0:
                    await asyncio.sleep(0.02)
                    continue
                for aid, f in self.feeds.items():
                    pa = taps[aid].pose_at()
                    while f.due(now):
                        if pa is None:
                            f.next_k += 1
                            continue
                        out = f.step(pa, world(f.next_k / f.fps))
                        tf = f.next_k / f.fps
                        seen = {o["entity_id"] for o in (out.get("truth") or {}).get(
                            "objects", []) if o.get("visible_frac", 1) > 0}
                        for eid in seen:
                            k = (aid, eid)
                            if k not in fov_since:
                                fov_since[k] = tf
                                gt("fov_enter", tf, asset=aid, entity=eid)
                            if scripted:
                                runner.on_gt("entity_in_fov", asset=aid, entity=eid,
                                             dwell_s=tf - fov_since[k])
                        for k in [k for k in fov_since if k[0] == aid and k[1] not in seen]:
                            gt("fov_exit", tf, asset=aid, entity=k[1], t_enter=fov_since.pop(k))
                    if f.gt is not None:
                        f.gt.pump(self.clock.now_ms())
                if scripted:
                    runner.tick(now)
                    if panel is not None:
                        for eid in [e for e in runner.fired if e not in narrated]:
                            narrated.add(eid)
                            ev = next((e for e in sc.events if e.id == eid), None)
                            said = f'  [operator says: "{ev.say}"]' if ev and ev.say else ""
                            panel.narrate(NARRATION.get(eid, eid) + said)
                    if now >= dur:
                        break
                elif inter_task is not None and inter_task.done():
                    break
                await asyncio.sleep(0.01)
            await fg.flush()
        finally:
            for (aid, eid), t_in in fov_since.items():
                gt("fov_exit", dur, asset=aid, entity=eid, t_enter=t_in)
            gt_fh.close()
            for t in (panel_task, inter_task):
                if t is not None:
                    t.cancel()
            if self.presser is not None:
                self.presser.close()
            if tm_task is not None:
                tm_task.cancel()
            await fg.close()
            for s in socks.values():
                s.close()
            for f in self.feeds.values():
                f.close()
                if f.gt is not None:
                    f.gt.close()
        _ = (lla_to_enu, origin)
        return {"fired": runner.fired, "log": runner.log[-200:], "hud_states": len(fg.states),
                "glasses_events": fg.events[-50:], "gt_modes": modes}


def main(argv: list[str]) -> int:
    try:
        a = validate(build_parser().parse_args(argv))
    except Refusal as r:
        print(r.msg, file=sys.stderr)
        return 2
    sup = Supervisor(a)
    if a.dry_run:
        sup.procs = sup.plan()
        sup.write_manifest()
        print(json.dumps({"run_dir": str(sup.run_dir), "speed": a.speed,
                          "allow_text_injection": a.allow_text_injection,
                          "processes": [p.name for p in sup.procs]}))
        return 0
    return sup.run()
