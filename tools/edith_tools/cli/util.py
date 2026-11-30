"""Shared helpers for WS-A CLI commands."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
from pathlib import Path

from edith_common.paths import repo_root

__all__ = ["adb_path", "android_home", "lan_ips", "repo_root", "run", "run_retry_429"]


def android_home() -> Path | None:
    for key in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        v = os.environ.get(key)
        if v and Path(v).is_dir():
            return Path(v)
    for cand in ("/opt/android-sdk", "~/Library/Android/sdk", "~/Android/Sdk",
                 "~/AppData/Local/Android/Sdk"):
        p = Path(cand).expanduser()
        if p.is_dir():
            return p
    return None


def adb_path() -> tuple[str | None, bool]:
    """(adb, on PATH?): PATH first, else the SDK's `platform-tools/adb`, else (None, False)."""
    if exe := shutil.which("adb"):
        return exe, True
    home = android_home()
    if home is not None and (home / "platform-tools" / "adb").exists():
        return str(home / "platform-tools" / "adb"), False
    return None, False


def lan_ips() -> list[str]:
    """This machine's LAN IPv4 addresses, best first (the route to a private/public address;
    nothing is sent), or ["127.0.0.1"]."""
    ips: list[str] = []
    for probe in ("10.255.255.255", "192.168.255.255", "8.8.8.8"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((probe, 1))
                ip = s.getsockname()[0]
        except OSError:
            continue
        if ip and not ip.startswith("127.") and ip not in ips:
            ips.append(ip)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except OSError:
        pass
    return ips or ["127.0.0.1"]


def run(cmd: list[str], cwd: Path | None = None, env: dict | None = None) -> int:
    print("+", " ".join(cmd), flush=True)
    return subprocess.call(cmd, cwd=cwd, env=env)


def run_retry_429(cmd: list[str], cwd: Path | None = None) -> int:
    """Run a Gradle command; retry once if Maven Central answered HTTP 429 (L27)."""
    for attempt in (1, 2):
        print("+", " ".join(cmd), flush=True)
        p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True)
        saw_429 = False
        assert p.stdout is not None
        for line in p.stdout:
            print(line, end="")
            if " 429" in line or "status code 429" in line or "Too Many Requests" in line:
                saw_429 = True
        rc = p.wait()
        if rc == 0 or not saw_429 or attempt == 2:
            return rc
        print("edith: HTTP 429 from a Maven repository; retrying once", flush=True)
    return rc
