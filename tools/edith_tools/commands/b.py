"""WS-B CLI commands: `edith up` (supervisor, D3a skeleton → D6), `edith stop` (HOLD ALL on a
running companion, SAF-11) and `edith bench pareto` (D22)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

from edith_tools.commands import stub

STOP_USAGE = "./edith stop [--port-base N] [--token T | --run-dir runs/<ts>]"


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else ""
    if cmd == "up":
        from edith_tools.supervisor import main as up

        return up(argv[1:])
    if cmd == "stop":
        return stop(argv[1:])
    return stub("b", "D22 pareto", argv)


def _newest_run(runs: Path) -> Path | None:
    """The run dir whose `token` was written last (the running companion's, normally)."""
    toks = sorted(runs.glob("*/token"), key=lambda p: p.stat().st_mtime) if runs.is_dir() else []
    return toks[-1].parent if toks else None


def stop(argv: list[str]) -> int:
    """`./edith stop`: POST `/ui/stop` (HOLD ALL, `source: companion`) to a running companion
    in any mode. The token is `--token`, else `<run dir>/token` (`--run-dir`, else the newest
    `runs/*/token`), else `EDITH_TOKEN`; the port base is `--port-base`, else the run's
    `supervisor.json`, else `EDITH_PORT_BASE`. Exit 0 when the companion issued the stop."""
    from edith_common.ports import port

    ap = argparse.ArgumentParser(prog="edith stop", usage=STOP_USAGE,
                                 description="HOLD ALL: send a safety stop to every drone of a "
                                             "running companion (POST /ui/stop).")
    ap.add_argument("--port-base", type=int, default=None)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--token")
    g.add_argument("--run-dir", type=Path)
    ap.add_argument("--timeout", type=float, default=3.0, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    run_dir = a.run_dir or (None if a.token else _newest_run(Path("runs")))
    token = a.token
    if token is None and run_dir is not None and (run_dir / "token").is_file():
        token = (run_dir / "token").read_text().strip()
    token = token or os.environ.get("EDITH_TOKEN")
    if not token:
        print(f"edith stop: no token (pass --token, or --run-dir with a token file)\n"
              f"usage: {STOP_USAGE}", file=sys.stderr)
        return 2
    base = a.port_base
    if base is None and run_dir is not None and (run_dir / "supervisor.json").is_file():
        try:
            base = json.loads((run_dir / "supervisor.json").read_text()).get("port_base")
        except (OSError, ValueError):
            base = None
    url = f"http://127.0.0.1:{port('http', 0, base)}/ui/stop"
    req = urllib.request.Request(url, data=b"{}", method="POST",
                                 headers={"Authorization": f"Bearer {token}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=a.timeout) as r:
            body = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            why = json.loads(e.read() or b"{}").get("error", "")
        except ValueError:
            why = ""
        print(f"edith stop: HOLD ALL NOT SENT ({e.code} {why}) at {url}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as e:
        print(f"edith stop: no companion answering at {url} ({e})", file=sys.stderr)
        return 1
    ss = body.get("stop") or {}
    not_sent = [f"{n.get('asset_id')} ({n.get('reason')})" for n in ss.get("not_sent", [])]
    print(f"edith stop: HOLD ALL sent to {ss.get('asset_ids', [])}"
          + (f"; NOT sent to {not_sent}" if not_sent else "")
          + f" (stop_id {ss.get('stop_id')})", flush=True)
    return 0 if body.get("ok") else 1
