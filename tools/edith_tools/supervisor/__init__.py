"""`./edith up`: the supervisor (PLAN §4.3, C61, C87, C94; architect r4 nit 2).

1. Validate flags (`validate`): `--emulator`/`--glasses` refused at `--speed` ≠ 1 (glasses
   durations are wall ms, C94); `--assets px4` forces speed 1 (C61); `--allow-text-injection`
   is set only with `--headless` (C87); with `--assets px4` every vehicle endpoint must be one
   the sim launcher started (local SITL/SIH listed in the launcher registry with a live pid),
   so headless text injection can never reach a Phase 1 vehicle (r4 nit 2). Every run gets a
   fresh random WS/panel token unless `--token` is given (L30).
2. Preflight: refuse a run dir that already holds a run, and refuse when anything already holds
   one of this run's ports (a stale `./edith up`, a standalone companion).
3. Export the ScaledClock env (`EDITH_T0_NS`, `EDITH_SPEED`) plus `EDITH_RUN_DIR`,
   `EDITH_PORT_BASE` and `EDITH_TOKEN`. With a scenario, the merged vehicle profile
   (`vehicle_profile` + `profile_overrides`) goes to `runs/<ts>/profile.yaml` and to every Mock
   and the companion; Mock gets the scenario's origin, seed and spawn points.
4. Start Mock ×N (`edith_sim.mock`), the in-process linkshaper, the fake CoT router, the
   companion and (with `--emulator`) the desktop HUD emulator; logs go to
   `runs/<ts>/logs/<name>.log`. Children die with the supervisor (PR_SET_PDEATHSIG on Linux;
   SIGTERM/SIGHUP/Ctrl-C all stop them).
5. Wait on the companion's `/healthz` (it must report this run's dir), then run the scenario
   (FakeGlasses, simd, gt, teammates) or the live demo (`demo.py`), watching the children.
   With `--demo --glasses` or `--demo --emulator` the panel drives the companion through
   `PanelGlasses` (loopback `/ui/say`, `/ui/stop`): the real glasses or the emulator are the
   only glasses session (SAF-5b), so a scenario with `--emulator` needs `--demo`.
6. Write `runs/<ts>/supervisor.json`, `runs/<ts>/token` (mode 600) and, on exit,
   `summary.json` (expects, CPU peak/p95, loop latencies, exit codes).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from edith_common.clock import ScaledClock
from edith_common.paths import repo_root
from edith_common.ports import MAX_BASE, port

__all__ = ["Refusal", "build_parser", "validate", "px4_endpoint_allowed", "Supervisor", "main",
           "LAUNCHER_REGISTRY"]

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
# Written by the sim's PX4 launcher (D15) for every SITL/SIH instance it starts:
# {"endpoints": [{"host": "127.0.0.1", "port": 14580, "pid": 1234, "instance": 0}]}
LAUNCHER_REGISTRY = Path("runs") / "px4_launcher.json"
YOLOX_MODEL = repo_root() / "models" / "yolox_tiny.onnx"   # --detector yolox (PER-6)
# Ports this run binds: (name, per-instance, protocol)
RUN_PORTS = [("ws", False, "tcp"), ("http", False, "tcp"), ("cot_router_tcp", False, "tcp"),
             ("cot_router_udp", False, "udp"), ("mesh_emu_companion", False, "udp"),
             ("mesh_emu_shaper", False, "udp"), ("shaper_from_vehicle", True, "udp"),
             ("vehicle", True, "udp"), ("companion_mavlink", True, "udp"),
             ("truth_tap", True, "udp"), ("rtp_video", True, "udp"),
             ("frame_meta", True, "udp"), ("detections", True, "udp")]


class Refusal(SystemExit):
    """A flag combination the supervisor refuses (exit code 2, message on stderr)."""

    def __init__(self, msg: str) -> None:
        super().__init__(2)
        self.msg = msg

    def __str__(self) -> str:
        return self.msg


class ChildDown(RuntimeError):
    """A supervised process exited (or the companion connection closed) mid-run."""


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="edith up", description="Start Mock drones, the "
                                 "linkshaper, the CoT router and the companion; run a scenario "
                                 "or the live demo. Presenter guide: docs/walkthroughs/companion-and-demo.md.")
    ap.add_argument("--headless", action="store_true",
                    help="no glasses: FakeGlasses types the scenario's utterances (text "
                         "injection on, C87)")
    ap.add_argument("--scenario", help="scenario YAML (assets, profile, origin, events, expect)")
    ap.add_argument("--assets", choices=["mock", "px4"], default="mock",
                    help="vehicles: Mock (default) or PX4 SITL/SIH (D15, not wired yet)")
    ap.add_argument("--n-assets", type=int, default=None,
                    help="Mock drones without a scenario (default 2; a scenario sets its own)")
    ap.add_argument("--detector", choices=["gt", "yolox", "off"], default="gt",
                    help="gt: simd ground-truth detector (default); yolox: the companion runs "
                         "tiled YOLOX-Tiny on the RTP video (./edith fetch models); off: no "
                         "cameras")
    ap.add_argument("--video", choices=["on", "off", "auto"], default=None,
                    help="simd RTP video (default: the scenario's `video`; auto is off with "
                         "--headless/--demo --detector gt, since only pixels need it: yolox, "
                         "the glasses' drone inset)")
    ap.add_argument("--speed", type=float, default=None, help="ScaledClock speed (default 1)")
    ap.add_argument("--emulator", choices=["sbs", "mono"], default=None,
                    help="also start the desktop HUD emulator (Gradle; speed 1, not headless); "
                         "with a scenario use --demo --emulator: the emulator is the glasses")
    ap.add_argument("--glasses", metavar="IP", nargs="?", const="lan", default=None,
                    help="with --demo: real glasses on the LAN (the presentation path; the "
                         "companion listens on every interface and prints the adb line)")
    ap.add_argument("--tak", choices=["mesh-emu", "mesh", "tcp", "off"], default="mesh-emu",
                    help="companion TAK transport (default mesh-emu via the linkshaper)")
    ap.add_argument("--px4-endpoint", action="append", default=[], metavar="HOST:PORT",
                    help="with --assets px4: an instance the sim launcher started")
    ap.add_argument("--port-base", type=int, default=None,
                    help=f"offset added to every port (0..{MAX_BASE}; default $EDITH_PORT_BASE)")
    ap.add_argument("--run-dir", help="output dir (default runs/<UTC ts>; must be new or empty)")
    ap.add_argument("--duration", type=float, default=None, help="sim seconds, then exit")
    ap.add_argument("--token", default=None,
                    help="WS and panel token (default: a fresh random token per run, printed "
                         "and written to runs/<ts>/token)")
    ap.add_argument("--dry-run", action="store_true", help="validate + write the plan only")
    ap.add_argument("--demo", action="store_true",
                    help="live terminal demo: type utterances, watch the panel (default "
                         "speed 1)")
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
    demo = getattr(a, "demo", False)
    if not demo and (getattr(a, "mic", False) or getattr(a, "wav", [])
                     or getattr(a, "script", False)):
        raise Refusal("edith up: --mic, --wav and --script are demo options (use --demo)")
    if a.glasses and not demo:
        raise Refusal("edith up: --glasses is the presentation path: use --demo --glasses "
                      "(docs/walkthroughs/companion-and-demo.md §D)")
    if a.emulator and a.scenario and not demo:
        raise Refusal("edith up: a scenario with --emulator is presenter-driven: use --demo "
                      "--emulator (the emulator is the only glasses session; a scripted run "
                      "would attach FakeGlasses too, SAF-5b). Scripted runs: --headless")
    if demo and (a.glasses or a.emulator):
        # Presentation path: real glasses on the LAN (or the desktop emulator) are the only
        # glasses session and drive the HUD; typed panel commands reach the companion only
        # over loopback HTTP (`/ui/say`, token-checked, PanelGlasses), never over the WS, so
        # text injection stays off (C87).
        what = "--glasses" if a.glasses else "--emulator"
        if a.glasses and a.emulator:
            raise Refusal("edith up: --glasses and --emulator are two glasses sessions: "
                          "pick one")
        if a.script or a.mic or a.wav:
            raise Refusal(f"edith up: --demo {what} is presenter-driven (the operator confirms "
                          "on the glasses); --script/--mic/--wav are for the headless demo")
        if a.assets != "mock":
            raise Refusal(f"edith up: --demo {what} runs only with --assets mock (typed "
                          "commands must never reach a Phase 1 vehicle)")
        if a.headless:
            raise Refusal(f"edith up: --demo {what} is not headless")
        a.demo_glasses = True
        a.scenario = a.scenario or "scenarios/demo_vignette.yaml"
        if a.speed is None:
            a.speed = 1.0
    elif demo:
        # The terminal demo is a headless session (no glasses; FakeGlasses types for the
        # presenter), so text injection is on and glasses/emulator are refused (C87).
        a.headless = True
        a.scenario = a.scenario or "scenarios/demo_vignette.yaml"
        if a.speed is None:
            a.speed = 1.0
    if missing := [w for w in getattr(a, "wav", []) or [] if not Path(w).is_file()]:
        raise Refusal(f"edith up: --wav {missing[0]}: no such file (paths are relative to the "
                      "repo root)")                                        # N11
    if a.token is None:
        a.token = secrets.token_hex(12)    # L30: never a fixed default (hex: never "-...")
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
    if a.port_base is None:
        try:
            a.port_base = int(os.environ.get("EDITH_PORT_BASE", "0") or 0)
        except ValueError:
            raise Refusal("edith up: EDITH_PORT_BASE must be an integer") from None
    if not 0 <= a.port_base <= MAX_BASE:
        raise Refusal(f"edith up: --port-base {a.port_base} out of range 0..{MAX_BASE} "
                      "(every port must stay <= 65535)")
    if getattr(a, "video", None) == "off" and a.detector == "yolox":
        raise Refusal("edith up: --detector yolox runs on the video: drop --video off")
    if a.n_assets is not None and not 1 <= a.n_assets <= 9:
        raise Refusal("edith up: --n-assets must be 1..9")
    a.allow_text_injection = bool(a.headless)
    return a


@dataclass
class Proc:
    name: str
    argv: list[str]
    popen: subprocess.Popen | None = None
    log: Path | None = None


def _die_with_parent() -> None:  # pragma: no cover - runs in the child between fork and exec
    """Linux: SIGTERM this child when the supervisor dies, even by SIGKILL (RUN-8)."""
    import ctypes

    with contextlib.suppress(Exception):
        ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG


def _port_busy(p: int, proto: str) -> bool:
    """True if something already holds `p` on loopback (bind probe; nothing is kept)."""
    kind = socket.SOCK_STREAM if proto == "tcp" else socket.SOCK_DGRAM
    with socket.socket(socket.AF_INET, kind) as s:
        if proto == "tcp":  # match aiohttp: TIME_WAIT is not "busy", a listener is
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", p))
        except OSError:
            return True
    return False


def _tail(path: Path | None, n: int = 15) -> str:
    try:
        lines = Path(path).read_text(errors="replace").splitlines()[-n:] if path else []
    except OSError:
        return ""
    return "\n".join("    " + ln for ln in lines)


@dataclass
class Supervisor:
    args: argparse.Namespace
    root: Path = field(default_factory=Path.cwd)
    procs: list[Proc] = field(default_factory=list)

    def __post_init__(self) -> None:
        a = self.args
        self.scenario = None
        if a.scenario:
            from edith_sim.scenario.model import load_scenario

            try:
                self.scenario = load_scenario(a.scenario)
            except (OSError, ValueError) as e:
                raise Refusal(f"edith up: cannot load scenario {a.scenario}: {e}") from e
            if a.speed > self.scenario.max_speed:      # STK-12: lint bounds hold up to it
                raise Refusal(f"edith up: --speed {a.speed:g} exceeds the scenario's max_speed "
                              f"{self.scenario.max_speed:g} ({a.scenario})")
            if a.n_assets is not None and a.n_assets != len(self.scenario.assets):
                raise Refusal(f"edith up: --n-assets {a.n_assets} disagrees with the scenario "
                              f"({len(self.scenario.assets)} assets); drop --n-assets")
        # Scenario t = 0 at T0, placed after the startup so the first events are not missed.
        delay = getattr(a, "t0_delay_s", None)
        self.t0_ns = time.time_ns() + int((8.0 if delay is None else delay) * 1e9) \
            if a.scenario else time.time_ns()
        self.clock = ScaledClock(self.t0_ns, a.speed)
        if a.run_dir:
            self.run_dir = Path(a.run_dir)
        else:
            ts = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
            self.run_dir = self.root / "runs" / ts
            n = 1
            while self.run_dir.exists():                 # two launches in one second
                n += 1
                self.run_dir = self.root / "runs" / f"{ts}-{n}"
        self.base = a.port_base                          # validate() resolved it
        os.environ["EDITH_PORT_BASE"] = str(self.base)  # in-process sim parts use port()
        self.relay = None

    # ------------------------------------------------------------------ plan
    def video_on(self) -> bool:
        """simd RTP video for this run: `--video`, else the scenario's `video`. `auto` is off
        when nothing needs pixels: `--detector gt` with --headless, --demo or --demo --glasses
        (B1); `--detector yolox`, `--video on` (the glasses' drone inset) turn it on."""
        from edith_sim.simd.__main__ import resolve_video

        a = self.args
        if self.scenario is None or a.detector == "off":
            return False
        return resolve_video(getattr(a, "video", None), self.scenario,
                             a.headless or getattr(a, "demo_glasses", False),
                             "gt" if a.detector == "gt" else "real")

    def assets(self) -> dict[str, int]:
        if self.scenario is not None:
            return {x.id: x.instance for x in self.scenario.assets}
        n = self.args.n_assets or 2
        return {f"drone{i + 1}": i for i in range(n)}

    @property
    def profile_path(self) -> Path:
        return self.run_dir / "profile.yaml"

    def profile(self) -> dict | None:
        """The scenario's merged vehicle profile (`vehicle_profile` + `profile_overrides`)."""
        if self.scenario is None:
            return None
        from edith_sim.profile import load_profile

        return load_profile(self.scenario.vehicle_profile, self.scenario.profile_overrides)

    def env(self) -> dict[str, str]:
        e = dict(os.environ)
        e.update(ScaledClock.env(self.t0_ns, self.args.speed))
        e["EDITH_RUN_DIR"] = str(self.run_dir)
        e["EDITH_PORT_BASE"] = str(self.base)
        e["EDITH_TOKEN"] = self.args.token
        a = self.args
        audio = getattr(a, "mic", False) or getattr(a, "wav", [])
        if getattr(a, "demo", False) and (audio or getattr(a, "demo_glasses", False)) \
                and not a.emulator:
            e.setdefault("EDITH_ASR", "preload")      # no model load on the first press
        elif a.headless or a.emulator:
            e.setdefault("EDITH_ASR", "off")          # typed/scripted, or no mic: no ASR
        e.pop("EDITH_LOCAL_SAY", None)
        if getattr(a, "demo_glasses", False):
            e["EDITH_LOCAL_SAY"] = "1"                # loopback-only /ui/say for the panel
        return e

    def plan(self) -> list[Proc]:
        a, py = self.args, sys.executable
        sc = self.scenario
        out: list[Proc] = []
        if a.assets == "mock":
            for aid, i in self.assets().items():
                if sc is None:
                    extra = ["--seed", str(i), "--spawn", str(8.0 * i), "0"]
                else:  # the same vehicle the lint pre-run flies (prerun.py)
                    sp, o = sc.asset(aid).spawn, sc.origin
                    extra = ["--seed", str(sc.seed), "--spawn", str(sp.e), str(sp.n),
                             "--profile", str(self.profile_path),
                             "--origin", str(o.lat), str(o.lon), str(o.alt_msl),
                             str(o.geoid_n_m)]
                out.append(Proc(f"mock_{aid}", [py, "-m", "edith_sim.mock", "--instance",
                                                str(i), *extra]))
        if a.tak != "off":
            out.append(Proc("cot_router", [py, "-m", "edith_tools.cot_router", "--log",
                                           str(self.run_dir / "cot_router.jsonl"),
                                           "--port-base", str(self.base)]))
        comp = [py, "-m", "edith_companion", "--run-dir", str(self.run_dir), "--token", a.token,
                *sum((["--asset", f"{aid}={i}"] for aid, i in self.assets().items()), [])]
        comp += ["--detector", {"off": "offload"}.get(a.detector, a.detector)]
        if a.allow_text_injection:
            comp.append("--allow-text-injection")
        if a.tak != "off":
            comp += ["--tak", a.tak]
        if a.scenario:
            comp += ["--scenario", str(a.scenario), "--profile", str(self.profile_path)]
        if a.glasses:
            cfg = self.run_dir / "companion.yaml"     # the glasses reach the laptop over Wi-Fi
            comp += ["--config", str(cfg)]
        out.append(Proc("companion", comp))
        if a.emulator:                                # token via EDITH_TOKEN (env)
            emu = [py, "-m", "edith_tools.cli", "hud", "emulator", "--connect",
                   f"ws://127.0.0.1:{port('ws', 0, self.base)}/v1/ws"]
            out.append(Proc("emulator", emu + (["--mono"] if a.emulator == "mono" else [])))
        return out

    def write_manifest(self) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "logs").mkdir(exist_ok=True)
        if self.args.glasses:
            (self.run_dir / "companion.yaml").write_text("host: 0.0.0.0\n")
        if (prof := self.profile()) is not None:
            import yaml

            self.profile_path.write_text(yaml.safe_dump(prof, sort_keys=False))
        tok = self.run_dir / "token"
        fd = os.open(tok, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(self.args.token + "\n")
        os.chmod(tok, 0o600)

        def redact(argv: list[str]) -> list[str]:
            return [("<runs/token>" if i and argv[i - 1] == "--token" else x)
                    for i, x in enumerate(argv)]

        man = {"t0_ns": self.t0_ns, "speed": self.args.speed, "port_base": self.base,
               "args": {k: ("<runs/token>" if k == "token" else v)
                        for k, v in vars(self.args).items()},
               "processes": [{"name": p.name, "argv": redact(p.argv)} for p in self.procs]}
        (self.run_dir / "supervisor.json").write_text(json.dumps(man, indent=2, default=str))

    # ------------------------------------------------------------------ preflight
    def preflight(self) -> str | None:
        """None if this run may start, else why not (nothing has been written yet)."""
        if self.args.assets == "px4":
            return ("edith up: --assets px4 is not wired yet (D15: no PX4 relay or companion "
                    "endpoint plumbing); --dry-run shows the plan")
        if self.args.detector == "yolox" and not YOLOX_MODEL.is_file():
            return (f"edith up: --detector yolox needs {YOLOX_MODEL} (run ./edith fetch "
                    "models), or use --detector gt")
        if self.run_dir.exists() and any(self.run_dir.iterdir()):
            return (f"edith up: refusing to reuse run dir {self.run_dir}: it already holds a "
                    "run (two runs would mix in events.jsonl). Pick a new --run-dir or "
                    "delete it")
        busy = []
        for name, per, proto in RUN_PORTS:
            for i in (self.assets().values() if per else [0]):
                p = port(name, i, self.base)
                if _port_busy(p, proto):
                    busy.append(f"{proto}/{p} ({name})")
        if busy:
            return (f"edith up: port(s) already in use: {', '.join(busy[:6])}"
                    f"{' …' if len(busy) > 6 else ''}. Is another ./edith up (or a companion) "
                    "still running? Stop it, or pass --port-base 100 (then WS is "
                    f"{port('ws', 0, 100)})")
        return None

    # ------------------------------------------------------------------ processes
    def start_linkshaper(self) -> None:
        """The linkshaper runs in-process so scenario jams reach it (`LinkControl.jam`)."""
        from edith_sim.linkshaper.relay import Relay
        from edith_sim.linkshaper.shaper import Shaper, WireLog

        self.shaper = Shaper(wire_log=WireLog(self.run_dir / "mavlink_wire.jsonl"))
        self.relay = Relay(self.shaper, self.clock, self.assets(),
                           tak=self.args.tak == "mesh-emu", base=self.base, t0_ns=self.t0_ns)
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
        if self.args.assets == "mock":
            self.start_linkshaper()
        env = self.env()
        pre = _die_with_parent if sys.platform.startswith("linux") else None
        for p in self.procs:
            p.log = self.run_dir / "logs" / f"{p.name}.log"
            with p.log.open("w") as fh:
                p.popen = subprocess.Popen(p.argv, env=env, stdout=fh, stderr=subprocess.STDOUT,
                                           stdin=subprocess.DEVNULL, cwd=self.root,
                                           preexec_fn=pre)

    def dead_child(self) -> Proc | None:
        return next((p for p in self.procs if p.popen is not None
                     and p.popen.poll() is not None), None)

    def child_down(self, p: Proc) -> ChildDown:
        return ChildDown(f"{p.name} exited (code {p.popen.returncode}); last lines of "
                         f"{p.log}:\n{_tail(p.log)}")

    def _cpu_sampler(self):
        """Sample total CPU% (supervisor + children) every 0.5 s on a thread; call to stop:
        -> {"peak", "p95", "n"}."""
        import threading

        import psutil

        samples: list[float] = []
        stop = threading.Event()
        me = psutil.Process()
        procs: dict[int, psutil.Process] = {}

        def tree() -> list[psutil.Process]:
            """The supervisor, its children and simd video processes known since the last
            sample; a new one is primed now and counted from the next sample on."""
            known = list(procs.values())
            with contextlib.suppress(psutil.Error):
                for pr in [me, *me.children(recursive=True)]:
                    if pr.pid not in procs:
                        procs[pr.pid] = pr
                        with contextlib.suppress(psutil.Error):
                            pr.cpu_percent(None)
            return known

        def run() -> None:
            tree()
            while not stop.wait(0.5):
                tot = 0.0
                for pr in tree():
                    with contextlib.suppress(psutil.Error):
                        tot += pr.cpu_percent(None)
                samples.append(tot)

        th = threading.Thread(target=run, daemon=True)
        th.start()

        def done() -> dict:
            stop.set()
            th.join(1.0)
            s = sorted(samples) or [0.0]
            return {"peak": round(s[-1], 1), "p95": round(s[int(0.95 * (len(s) - 1))], 1),
                    "n": len(samples)}

        return done

    def healthz_url(self) -> str:
        return f"http://127.0.0.1:{port('http', 0, self.base)}/healthz"

    def wait_healthy(self, timeout_s: float = 20.0) -> dict:
        """The companion's /healthz, once it answers for *this* run's dir (a stale companion
        on the port is refused, not mistaken for ours)."""
        deadline = time.monotonic() + timeout_s
        last = None
        while time.monotonic() < deadline:
            if (p := self.dead_child()) is not None:
                raise self.child_down(p)
            try:
                with urllib.request.urlopen(self.healthz_url(), timeout=1.0) as r:
                    h = json.loads(r.read())
            except (OSError, ValueError) as e:
                last = e
                time.sleep(0.2)
                continue
            theirs = h.get("run_dir")
            if theirs is None or Path(theirs).resolve() != self.run_dir.resolve():
                raise RuntimeError(f"another companion answers {self.healthz_url()} (run dir "
                                   f"{theirs}): stop it, or pass --port-base")
            return h
        raise TimeoutError(f"companion /healthz not up in {timeout_s} s ({last}); see "
                           f"{self.run_dir / 'logs' / 'companion.log'}")

    def stop(self) -> dict[str, int | None]:
        if self.relay is not None:
            with contextlib.suppress(Exception):
                self.relay.stop()
            self.relay = None
        for p in reversed(self.procs):
            if p.popen is not None and p.popen.poll() is None:
                with contextlib.suppress(OSError):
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

    # ------------------------------------------------------------------ run
    def run(self) -> int:
        if (why := self.preflight()) is not None:
            print(why, file=sys.stderr)
            return 2
        summary: dict = {"ok": False}
        interactive = self.args.demo and not self.args.script
        old = {}

        def on_signal(signum, _frame):
            raise KeyboardInterrupt(signal.Signals(signum).name)

        for sig in (signal.SIGTERM, signal.SIGHUP):
            with contextlib.suppress(ValueError, OSError):    # not the main thread: skip
                old[sig] = signal.signal(sig, on_signal)
        try:
            self.start()
            summary["healthz"] = self.wait_healthy()
            print(f"edith up: healthy; run dir {self.run_dir}; token {self.args.token}",
                  flush=True)
            if self.args.scenario:
                import asyncio

                from edith_tools.supervisor.expects import evaluate_run, loop_latencies

                cpu = self._cpu_sampler()
                try:
                    summary["scenario"] = asyncio.run(self.run_scenario())
                finally:
                    c = cpu()
                    summary["cpu_peak_pct"], summary["cpu_p95_pct"] = c["peak"], c["p95"]
                summary["latencies_ms"] = loop_latencies(self.run_dir)
                if interactive:
                    summary["ok"] = True
                    return 0
                time.sleep(1.0)  # let the last log lines land
                ex = evaluate_run(self.run_dir, self.t0_ns, summary["scenario"]["fired"],
                                  self.args.duration or self.scenario.duration_s,
                                  self.scenario.expect)
                summary["expects"] = ex
                summary["t0_ns"] = self.t0_ns
                for r in ex["results"]:
                    print(f"  expect {r['i']:2d} {'PASS' if r['ok'] else 'FAIL'}  "
                          f"{r['detail'][:150]}", flush=True)
                print(f"edith up: expects {ex['passed']} passed, {ex['failed']} failed; "
                      f"CPU peak {c['peak']:.0f}% p95 {c['p95']:.0f}%", flush=True)
                summary["ok"] = not (self.args.headless and ex["failed"])
            elif self.args.duration is not None:
                end = time.monotonic() + self.args.duration / self.args.speed
                while time.monotonic() < end:
                    if (p := self.dead_child()) is not None:
                        raise self.child_down(p)
                    time.sleep(0.2)
                summary["ok"] = True
            else:
                while (p := self.dead_child()) is None:
                    time.sleep(0.5)
                summary["ok"] = p.name == "emulator"          # closing the window ends it
                if not summary["ok"]:
                    raise self.child_down(p)
        except KeyboardInterrupt as e:
            summary["ok"] = interactive                       # Ctrl-C is how a demo ends
            summary["error"] = f"interrupted ({str(e) or 'SIGINT'})"
            print(f"\nedith up: {summary['error']}; stopping", file=sys.stderr, flush=True)
        except (RuntimeError, TimeoutError, ConnectionError) as e:   # before OSError (R2-7)
            summary["ok"] = False
            summary["error"] = str(e)
            print(f"edith up: {e}", file=sys.stderr)
        except OSError as e:
            summary["error"] = f"{e} (a port in use? another ./edith up? try --port-base 100)"
            print(f"edith up: {summary['error']}", file=sys.stderr)
        finally:
            with contextlib.suppress(KeyboardInterrupt):
                summary["exit_codes"] = self.stop()
            for sig, h in old.items():
                signal.signal(sig, h)
            if self.run_dir.is_dir():
                (self.run_dir / "summary.json").write_text(json.dumps(summary, indent=2,
                                                                      default=str))
        return 0 if summary["ok"] else 1

    async def run_scenario(self) -> dict:
        """Host the WS-D ScenarioRunner with FakeGlasses on the real WS (sim §5.1, C87), the
        simd cameras + gt_detector (D7, video off for `--headless --detector gt`) and the WS-F
        teammate sim in this process; record GT (`gt_events.jsonl`) for the expect evaluator.
        Scenario time t = 0 is the exported ScaledClock T0 (set `t0_delay_s` in the future).
        Raises `ChildDown` when a child exits or the companion connection closes."""
        import asyncio

        from edith_common.io import load_yaml
        from edith_common.px4.modes import mode_name
        from edith_sim.runner.runner import AlertJoin, ScenarioRunner
        from edith_sim.simd.__main__ import build_feeds, world_fn
        from edith_sim.simd.tap import MavTap
        from pymavlink.dialects.v20 import common as mavlink

        from edith_tools.fake_glasses import FakeGlasses

        sc = self.scenario
        sc_dict = load_yaml(Path(self.args.scenario).read_text())
        self.presser = None
        panel = None
        if getattr(self.args, "demo_glasses", False):
            from edith_tools.cli.util import lan_ips
            from edith_tools.supervisor.demo import EMULATOR_BANNER, PanelGlasses, glasses_banner

            fg = PanelGlasses(port("http", 0, self.base), self.args.token, self.clock)
            await fg.connect(5.0)
            if self.args.emulator:
                print(EMULATOR_BANNER, flush=True)
            else:
                ips = [self.args.glasses] if self.args.glasses not in (None, "lan") \
                    else lan_ips()
                print(glasses_banner(ips, port("ws", 0, self.base), self.args.token),
                      flush=True)
        else:
            fg = FakeGlasses(f"ws://127.0.0.1:{port('ws', 0, self.base)}/v1/ws",
                             self.args.token, clock=self.clock)
            await fg.connect(5.0)
        self.glasses = fg
        if self.args.demo:
            from edith_tools.supervisor.demo import DemoPanel

            panel = DemoPanel(fg, self.run_dir, self.t0_ns)
            if not self.args.demo_glasses:
                from edith_tools.supervisor.demo import AudioPresser, setup_mic

                self.presser = AudioPresser(fg)
                if getattr(self.args, "mic", False):
                    setup_mic(self.presser, panel)
        detector = "gt" if self.args.detector == "gt" else "real"
        # Render + encode run in a child process per feed, never on this loop (B1, R2-1).
        feeds = build_feeds(sc, self.run_dir, self.video_on(), self.clock, "127.0.0.1",
                            detector, offload=True) if self.args.detector != "off" else []
        self.feeds = {f.asset.id: f for f in feeds}
        world = world_fn(sc)
        join = AlertJoin(self.run_dir / "events.jsonl",
                         [self.run_dir / f"gt_dets_{a.instance}.jsonl" for a in sc.assets])
        runner = ScenarioRunner(sc, fg, links=self, join=join, headless=self.args.headless)
        self.runner = runner
        scripted = not (self.args.demo and not self.args.script)
        panel_task = inter_task = None
        if panel is not None:
            from edith_tools.supervisor.demo import NARRATION, interactive

            panel_task = asyncio.create_task(panel.run())
            for w in getattr(self.args, "wav", []) or []:
                try:
                    await self.presser.press_wav(w)
                    panel.p(f"  >> WAV press sent: {w}")
                except (OSError, ValueError, ConnectionError, TimeoutError) as e:
                    panel.p(f"  WAV press failed ({w}): {e}")
            if not scripted:
                inter_task = asyncio.create_task(interactive(self, panel))
        narrated: set[str] = set()
        assets = {a.id: a.instance for a in sc.assets}
        taps = {aid: MavTap(i, bind=False) for aid, i in assets.items()}
        socks, parsers = {}, {}
        tm_task = None
        gt_fh = (self.run_dir / "gt_events.jsonl").open("w", buffering=1)

        def gt(kind: str, t: float, **kw) -> None:
            gt_fh.write(json.dumps({"kind": kind, "t": round(t, 3), **kw}) + "\n")

        modes: dict[str, str] = {}
        alts: dict[str, float] = {}
        fov_since: dict[tuple[str, str], float] = {}
        dur = self.args.duration if self.args.duration is not None else sc.duration_s
        last_pose_log: dict[str, float] = {}
        next_check = 0.0
        tick = 30.0 if panel is None else math.inf      # headless progress line (N10)
        try:
            for aid, i in assets.items():
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                socks[aid], parsers[aid] = s, mavlink.MAVLink(None)
                s.bind(("127.0.0.1", port("truth_tap", i, self.base)))
                s.setblocking(False)
            if self.args.tak == "mesh-emu" and sc_dict.get("teammates"):
                from edith_sim.teammates import TeammateSim

                tsim = TeammateSim(sc_dict, self.clock, t0_ms=self.t0_ns // 1_000_000,
                                   base=self.base)
                tm_task = asyncio.create_task(tsim.run(sc.duration_s))
            while True:
                if time.monotonic() >= next_check:        # RUN-3: never run blind
                    next_check = time.monotonic() + 0.5
                    if (p := self.dead_child()) is not None:
                        if p.name == "emulator" and not scripted:
                            break                         # closing the window ends the demo
                        raise self.child_down(p)
                    if getattr(fg, "closed", False):
                        raise ChildDown(f"companion WebSocket closed: {fg.error}; last lines "
                                        f"of logs/companion.log:\n"
                                        f"{_tail(self.run_dir / 'logs' / 'companion.log')}")
                    if inter_task is not None and inter_task.done():
                        if (e := inter_task.exception()) is not None:
                            raise RuntimeError(f"presenter input loop failed: {e!r}") from e
                        break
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
                if now >= tick:
                    tick += 30.0
                    print(f"  t={now:4.0f}/{dur:.0f} s · events fired {len(runner.fired)}/"
                          f"{len(sc.events)}", flush=True)
                if scripted:
                    try:
                        runner.tick(now)
                    except ConnectionError as e:
                        raise ChildDown(f"companion connection lost: {e}") from e
                    if panel is not None:
                        for eid in [e for e in runner.fired if e not in narrated]:
                            narrated.add(eid)
                            ev = next((e for e in sc.events if e.id == eid), None)
                            said = f'  [operator says: "{ev.say}"]' if ev and ev.say else ""
                            panel.narrate(NARRATION.get(eid, eid) + said)
                    if now >= dur:
                        break
                await asyncio.sleep(0.01)
            try:
                await fg.flush(5.0)
            except (ConnectionError, TimeoutError) as e:
                raise ChildDown(f"could not deliver the last glasses messages: {e!r}") from e
        except ChildDown as e:
            if panel is not None:
                panel.down(str(e).splitlines()[0])
            raise
        finally:
            for (aid, eid), t_in in fov_since.items():
                gt("fov_exit", dur, asset=aid, entity=eid, t_enter=t_in)
            gt_fh.close()
            for t in (panel_task, inter_task, tm_task):
                if t is not None:
                    t.cancel()
            if self.presser is not None:
                self.presser.close()
            with contextlib.suppress(Exception):
                await fg.close()
            for s in socks.values():
                s.close()
            for f in self.feeds.values():
                f.close()
                if f.gt is not None:
                    f.gt.close()
        return {"fired": runner.fired, "log": runner.log[-200:], "hud_states": len(fg.states),
                "glasses_events": fg.events[-50:], "gt_modes": modes,
                "video": {aid: dict(f.stats) for aid, f in self.feeds.items() if f.video}}


def main(argv: list[str]) -> int:
    try:
        a = validate(build_parser().parse_args(argv))
        sup = Supervisor(a)
    except Refusal as r:
        print(r.msg, file=sys.stderr)
        return 2
    if a.dry_run:
        sup.procs = sup.plan()
        sup.write_manifest()
        print(json.dumps({"run_dir": str(sup.run_dir), "speed": a.speed,
                          "allow_text_injection": a.allow_text_injection,
                          "processes": [p.name for p in sup.procs]}))
        return 0
    return sup.run()
