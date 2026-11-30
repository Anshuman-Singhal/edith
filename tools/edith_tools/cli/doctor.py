"""`./edith doctor`: toolchain, SDK, adb and port checks (PLAN §4.3, D0)."""

from __future__ import annotations

import argparse
import platform
import re
import shutil
import socket
import subprocess
import sys

from edith_common.ports import port, port_base

from edith_tools.cli.util import adb_path, android_home, repo_root

REQUIRED_PLATFORMS = ("34", "35", "36")
REQUIRED_BUILD_TOOLS = "36.0.0"
GRADLE_WRAPPER = "8.14.3"
TCP_PORTS = ("ws", "http", "cot_router_tcp")       # + $EDITH_PORT_BASE, like ./edith up
UDP_PORTS = ("cot_router_udp", "mesh_emu_companion")
GCS_UDP = 14550                                     # QGroundControl's port: never shifted


class Report:
    def __init__(self) -> None:
        self.fail = 0
        self.warn = 0

    def ok(self, what: str, detail: str) -> None:
        print(f"  ok    {what:<14} {detail}")

    def bad(self, what: str, detail: str, hint: str = "") -> None:
        self.fail += 1
        print(f"  FAIL  {what:<14} {detail}" + (f"\n        -> {hint}" if hint else ""))

    def note(self, what: str, detail: str) -> None:
        self.warn += 1
        print(f"  warn  {what:<14} {detail}")


def _out(cmd: list[str]) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return (r.stdout + r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def check_python(r: Report) -> None:
    v = sys.version_info
    s = f"Python {v.major}.{v.minor}.{v.micro}"
    (r.ok if (v.major, v.minor) == (3, 13) else r.bad)("python", s)
    uv = shutil.which("uv")
    if uv:
        r.ok("uv", _out([uv, "--version"]))
    else:
        r.bad("uv", "not found", "https://docs.astral.sh/uv/")


def check_java(r: Report) -> None:
    java = shutil.which("java")
    if not java:
        r.bad("java", "not found", "install a JDK 21 (Temurin)")
        return
    out = _out([java, "-version"])
    m = re.search(r'version "(\d+)', out)
    major = int(m.group(1)) if m else 0
    line = next((ln for ln in out.splitlines() if "version" in ln), "?")
    if major == 21:
        r.ok("java", f"Java {major} ({line})")
    elif major >= 17:
        r.note("java", f"Java {major}; JDK 21 is the pinned toolchain ({line})")
    else:
        r.bad("java", line, "install a JDK 21")


def check_gradle(r: Report) -> None:
    props = repo_root() / "glasses" / "gradle" / "wrapper" / "gradle-wrapper.properties"
    if props.is_file():
        m = re.search(r"gradle-([\d.]+)-(?:bin|all)\.zip", props.read_text())
        ver = m.group(1) if m else "?"
        (r.ok if ver == GRADLE_WRAPPER else r.bad)("gradle", f"Gradle {ver} (wrapper)")
        return
    g = shutil.which("gradle")
    sysver = ""
    if g:
        m = re.search(r"Gradle ([\d.]+)", _out([g, "--version"]))
        sysver = m.group(1) if m else "?"
    r.note("gradle", f"wrapper not present yet (WS-G); system Gradle {sysver or 'absent'}; "
           f"pinned wrapper is Gradle {GRADLE_WRAPPER}")


def check_android(r: Report, skip: bool) -> None:
    home = android_home()
    if home is None:
        (r.note if skip else r.bad)("android-sdk", "not found",
                                    "set ANDROID_HOME; see docs/bringup/INSTALL.md")
        return
    plats = sorted(p.name.removeprefix("android-") for p in (home / "platforms").glob("android-*"))
    tools = sorted(p.name for p in (home / "build-tools").glob("*"))
    missing = [p for p in REQUIRED_PLATFORMS if p not in plats]
    detail = f"Android SDK platforms {','.join(plats)}; build-tools {', '.join(tools)} ({home})"
    if missing or REQUIRED_BUILD_TOOLS not in tools:
        (r.note if skip else r.bad)(
            "android-sdk", detail,
            "sdkmanager 'platforms;android-34' 'platforms;android-35' 'platforms;android-36' "
            "'build-tools;36.0.0' 'platform-tools'")
    else:
        r.ok("android-sdk", f"Android SDK platforms {','.join(REQUIRED_PLATFORMS)}; "
             f"build-tools {REQUIRED_BUILD_TOOLS} ({home})")
    adb, on_path = adb_path()
    if adb:
        r.ok("adb", f"{adb} ({'on PATH' if on_path else 'not on PATH; add platform-tools to PATH'})")
    else:
        (r.note if skip else r.bad)("adb", "not found", "sdkmanager 'platform-tools'")


def _bind(p: int, kind: int) -> bool:
    """True if `p` is free. TCP binds with SO_REUSEADDR like `./edith up` (aiohttp), so a
    TIME_WAIT left by a finished run is free and only a live listener counts as in use (F5)."""
    with socket.socket(socket.AF_INET, kind) as s:
        if kind == socket.SOCK_STREAM:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", p))
        except OSError:
            return False
    return True


def check_ports(r: Report) -> None:
    base = port_base()
    hint = ("another ./edith up, companion or selftest? stop it, or use --port-base / "
            "EDITH_PORT_BASE")
    for proto, names, kind in (("tcp", TCP_PORTS, socket.SOCK_STREAM),
                               ("udp", UDP_PORTS, socket.SOCK_DGRAM)):
        for name in names:
            p = port(name, 0, base)
            if _bind(p, kind):
                r.ok(f"{proto}/{p}", f"{name} free")
            else:
                r.bad(f"{proto}/{p}", f"{name} in use", hint)
    if _bind(GCS_UDP, socket.SOCK_DGRAM):
        r.ok(f"udp/{GCS_UDP}", "gcs free")
    else:
        r.bad(f"udp/{GCS_UDP}", "in use", "QGroundControl or another GCS holds 14550")


def check_demo(r: Report) -> None:
    """`--demo` preflight for a presentation: the ASR models load and the mic opens."""
    from edith_companion.voice import models

    why = models.missing("moonshine")
    if why:
        r.bad("moonshine", why, "./edith fetch voice (needs `uv sync --all-extras`)")
    else:
        try:
            from edith_companion.voice.asr import LazyEngine

            eng = LazyEngine.moonshine()
            eng.get()
            r.ok("moonshine", f"loads ({eng.name})")
        except Exception as e:  # noqa: BLE001 - report any load failure (RUN-14)
            r.bad("moonshine", f"present but fails to load: {type(e).__name__}: {e}",
                  "uv sync --all-extras; ./edith fetch voice")
    try:
        import sounddevice as sd  # type: ignore[import-not-found]

        dev = sd.query_devices(kind="input")
        with sd.InputStream(samplerate=16_000, channels=1, dtype="float32"):
            pass
        r.ok("mic", f"16 kHz input opens ({dev.get('name', '?')})")
    except Exception as e:  # noqa: BLE001 - ImportError, PortAudio, no device, bad rate
        from edith_tools.supervisor.demo import mic_install_hint

        why = f"{type(e).__name__}: {e}"
        r.note("mic", f"--mic will fall back to typing: {why}\n        -> {mic_install_hint(why)}")


def check_platform_notes(r: Report) -> None:
    if sys.platform == "darwin" and platform.machine() == "x86_64":
        r.note("moonshine", "Intel macOS: moonshine-voice wheels are UNVERIFIED; "
               "run the voice paths on a Linux or arm64 machine (typed --demo still works)")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="edith doctor")
    ap.add_argument("--skip-android", action="store_true",
                    help="treat missing Android SDK/adb as a warning (Python-only machines)")
    ap.add_argument("--demo", action="store_true",
                    help="also check what the live demo needs: Moonshine loads, the mic opens")
    a = ap.parse_args(argv)
    r = Report()
    print(f"edith doctor ({platform.system()} {platform.machine()}, root {repo_root()})")
    check_python(r)
    check_java(r)
    check_gradle(r)
    check_android(r, a.skip_android)
    check_ports(r)
    if a.demo:
        check_demo(r)
    check_platform_notes(r)
    print(f"{r.fail} failed, {r.warn} warnings")
    return 1 if r.fail else 0
