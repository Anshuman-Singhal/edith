"""WS-H CLI helpers (D11): the Kotlin HUD emulator.

    h emulator [ARGS...]            # :emulator-desktop:run --args="ARGS" (window; see hud.md §11)
    h replay-goldens [--out DIR]    # D3c golden HudStates -> runs/hud/goldens.jsonl -> emulator --replay

`./edith glasses test|golden` (WS-G) already run the hud-core / emulator JVM tests and goldens.
Not routed from `./edith` yet (ROUTES is WS-A's); run as `uv run python -m edith_tools.commands.h`.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path

from edith_tools.commands import g


def write_goldens_jsonl(out: Path) -> int:
    """Concatenate companion/tests/hud/golden/*.json into one HudState-per-line JSONL."""
    files = sorted((g.ROOT / "companion/tests/hud/golden").glob("*.json"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(json.loads(f.read_text()), separators=(",", ":")) + "\n" for f in files))
    return len(files)


def cmd_emulator(argv: list[str]) -> int:
    return g.gradle([":emulator-desktop:run", f"--args={shlex.join(argv)}"])


def cmd_replay_goldens(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="h replay-goldens")
    ap.add_argument("--out", default="runs/hud/replay")
    a = ap.parse_args(argv)
    jsonl = g.ROOT / "runs/hud/goldens.jsonl"
    n = write_goldens_jsonl(jsonl)
    print(f"h replay-goldens: {n} states -> {jsonl}")
    out = Path(a.out) if Path(a.out).is_absolute() else g.ROOT / a.out
    return cmd_emulator(["--replay", str(jsonl), "--out", str(out)])


COMMANDS = {"emulator": cmd_emulator, "replay-goldens": cmd_replay_goldens}


def main(argv: list[str]) -> int:
    if argv and argv[0] == "hud":  # routed as `./edith hud ...`
        argv = argv[1:]
    if not argv or argv[0] in ("-h", "--help") or argv[0] not in COMMANDS:
        print(__doc__)
        return 0 if argv and argv[0] in ("-h", "--help") else 2
    return COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
