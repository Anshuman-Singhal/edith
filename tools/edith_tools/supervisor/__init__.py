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
    ap.add_argument("--glasses", metavar="IP", default=None, help="real glasses on the LAN")
    ap.add_argument("--tak", choices=["mesh-emu", "mesh", "tcp", "off"], default="mesh-emu")
    ap.add_argument("--px4-endpoint", action="append", default=[], metavar="HOST:PORT")
    ap.add_argument("--port-base", type=int, default=None)
    ap.add_argument("--run-dir")
    ap.add_argument("--duration", type=float, default=None, help="sim seconds, then exit")
    ap.add_argument("--token", default="edith-dev")
    ap.add_argument("--dry-run", action="store_true", help="validate + write the plan only")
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
        self.t0_ns = time.time_ns()
        self.clock = ScaledClock(self.t0_ns, a.speed)
        ts = time.strftime("%Y%m%dT%H%M%S", time.gmtime(self.t0_ns / 1e9))
        self.run_dir = Path(a.run_dir) if a.run_dir else self.root / "runs" / ts
        self.base = a.port_base if a.port_base is not None else int(
            os.environ.get("EDITH_PORT_BASE", "0") or 0)

    def env(self) -> dict[str, str]:
        e = dict(os.environ)
        e.update(ScaledClock.env(self.t0_ns, self.args.speed))
        e["EDITH_RUN_DIR"] = str(self.run_dir)
        e["EDITH_PORT_BASE"] = str(self.base)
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
        out.append(Proc("companion", comp))
        return out

    def write_manifest(self) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "logs").mkdir(exist_ok=True)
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
        from edith_sim.linkshaper.shaper import jam_windows

        self.shaper.add(*jam_windows(self.relay.sim_s(), duration_s, links))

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
                                       cwd=self.root)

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

                summary["scenario"] = asyncio.run(self.run_scenario())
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
        """Host the WS-D ScenarioRunner with FakeGlasses on the real WS (sim §5.1, C87).
        GT `asset_mode` comes from the unimpaired truth tap (HEARTBEAT custom_mode)."""
        import asyncio
        import socket

        from edith_common.px4.modes import mode_name
        from edith_sim.runner.runner import AlertJoin, ScenarioRunner
        from edith_sim.scenario.model import load_scenario
        from pymavlink.dialects.v20 import common as mavlink

        from edith_tools.fake_glasses import FakeGlasses

        sc = load_scenario(self.args.scenario)
        fg = FakeGlasses(f"ws://127.0.0.1:{port('ws', 0, self.base)}/v1/ws", self.args.token,
                         clock=self.clock)
        await fg.connect(5.0)
        join = AlertJoin(self.run_dir / "events.jsonl",
                         sorted(self.run_dir.glob("gt_dets_*.jsonl")))
        runner = ScenarioRunner(sc, fg, links=self, join=join, headless=self.args.headless)
        taps, parsers, modes = {}, {}, {}
        for aid, i in self.assets().items():
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind(("127.0.0.1", port("truth_tap", i, self.base)))
            s.setblocking(False)
            taps[aid], parsers[aid] = s, mavlink.MAVLink(None)
        t0 = self.clock.now_ns()
        dur = self.args.duration if self.args.duration is not None else sc.duration_s
        try:
            while True:
                now = (self.clock.now_ns() - t0) / 1e9
                for aid, s in taps.items():
                    while True:
                        try:
                            data = s.recv(65535)
                        except BlockingIOError:
                            break
                        for m in parsers[aid].parse_buffer(data) or []:
                            if m.get_type() == "HEARTBEAT" and m.type != 6:
                                name = mode_name(m.custom_mode)
                                if modes.get(aid) != name:
                                    modes[aid] = name
                                    runner.on_gt("asset_mode", asset=aid, mode=name)
                runner.tick(now)
                if now >= dur:
                    break
                await asyncio.sleep(0.02)
            await fg.flush()
        finally:
            await fg.close()
            for s in taps.values():
                s.close()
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
