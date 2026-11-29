"""WS-B CLI commands: `edith up` (supervisor, D3a skeleton → D6) and `edith bench pareto` (D22)."""

from __future__ import annotations

from edith_tools.commands import stub


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else ""
    if cmd == "up":
        from edith_tools.supervisor import main as up

        return up(argv[1:])
    return stub("b", "D22 pareto", argv)
