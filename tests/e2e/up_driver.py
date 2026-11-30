"""Test driver for `edith up` runs (seeded from the presenter dry run's `drive.py` and
`glasses_client.py`): a child with a stdin pipe whose output lines are timestamped as they
arrive, plus a simulated real-glasses client (FakeGlasses, role `glasses`) on its own thread."""

from __future__ import annotations

import asyncio
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class Up:
    """`python -m edith_tools.cli up ARGS` in its own process group; `lines` is
    [(monotonic s, text)], prompts (`say> `) flushed as lines of their own."""

    def __init__(self, args: list[str], env: dict | None = None) -> None:
        self.t0 = time.monotonic()
        self.lines: list[tuple[float, str]] = []
        self._lock = threading.Lock()
        self.p = subprocess.Popen([sys.executable, "-m", "edith_tools.cli", "up", *args],
                                  cwd=ROOT, env=env, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0,
                                  start_new_session=True)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        buf = b""
        while ch := self.p.stdout.read(1):
            buf += ch
            if ch == b"\n" or buf.endswith(b"say> "):
                with self._lock:
                    self.lines.append((time.monotonic(), buf.decode(errors="replace").rstrip()))
                buf = b""

    def text(self) -> str:
        with self._lock:
            return "\n".join(s for _, s in self.lines)

    def send(self, line: str) -> float:
        t = time.monotonic()
        self.p.stdin.write((line + "\n").encode())
        self.p.stdin.flush()
        return t

    def wait(self, pattern: str, timeout: float = 30.0, after: float = 0.0) -> float | None:
        """Monotonic time of the first line after `after` matching `pattern` (None on timeout)."""
        rx, end = re.compile(pattern), time.monotonic() + timeout
        while True:
            with self._lock:
                hit = next((t for t, s in self.lines if t >= after and rx.search(s)), None)
            if hit is not None or time.monotonic() >= end or self.p.poll() is not None:
                return hit
            time.sleep(0.01)

    def stop(self, timeout: float = 30.0) -> int:
        try:
            if self.p.poll() is None:
                with _suppress():
                    self.send("/quit")
            return self.p.wait(timeout)
        except subprocess.TimeoutExpired:
            os.killpg(self.p.pid, signal.SIGINT)
            try:
                return self.p.wait(15)
            except subprocess.TimeoutExpired:
                os.killpg(self.p.pid, signal.SIGKILL)
                return self.p.wait()


class _suppress:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return exc[0] is not None and issubclass(exc[0], OSError)


class Glasses:
    """A simulated pair of real glasses: FakeGlasses with role `glasses` (emits card_shown /
    alert_shown from hud.state) connected on a thread of its own until `close()`."""

    def __init__(self, url: str, token: str) -> None:
        from edith_tools.fake_glasses import FakeGlasses

        self.g = FakeGlasses(url, token, role="glasses", src="glasses")
        self.error: BaseException | None = None
        self._loop = asyncio.new_event_loop()
        self._up = threading.Event()
        self._done: asyncio.Event | None = None
        self._th = threading.Thread(target=self._run, daemon=True)
        self._th.start()
        if not self._up.wait(20) or self.error is not None:
            raise RuntimeError(f"glasses did not connect: {self.error!r}")

    def _run(self) -> None:
        async def main():
            self._done = asyncio.Event()
            try:
                await self.g.connect(timeout_s=10)
            except BaseException as e:  # noqa: BLE001 - reported to the test
                self.error = e
                self._up.set()
                return
            self._up.set()
            await self._done.wait()
            await self.g.close()

        self._loop.run_until_complete(main())

    def close(self) -> None:
        if self._done is not None:
            self._loop.call_soon_threadsafe(self._done.set)
        self._th.join(10)
