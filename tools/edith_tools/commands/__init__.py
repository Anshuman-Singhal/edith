"""CLI modules, one per Phase B workstream letter (b runtime, c voice, d sim, e perception,
f TAK/cost, g glasses, h HUD).

Each ``<ws>.py`` exposes ``main(argv: list[str]) -> int`` where ``argv[0]`` is the
top-level command (``up``, ``scenario``, ``bench``...). P1 stubs return 2 until built.
"""

from __future__ import annotations

# top-level command -> module letter (PLAN §4.3)
ROUTES: dict[str, str] = {
    "up": "b",        # supervisor
    "stop": "b",      # HOLD ALL on a running companion (POST /ui/stop, SAF-11)
    "scenario": "d",  # scenario lint
    "sim": "d",       # record-px4
    "glasses": "g",   # gradle, dist, install, selftest --serve
    "cost": "f",      # cost model
    "hud": "h",       # emulator, replay-goldens
}

BENCH_ROUTES: dict[str, str] = {
    "goal1": "c",
    "goal2": "e",
    "placement": "e",
    "pareto": "b",
}


def route_bench(rest: list[str]) -> str:
    """Owner of `bench <sub>`; no sub, help and unknown subs go to e (it prints the usage)."""
    return BENCH_ROUTES.get(rest[0] if rest else "", "e")


def stub(ws: str, deliverable: str, argv: list[str]) -> int:
    import sys

    print(f"edith {' '.join(argv)}: not built yet ({deliverable}, P1)", file=sys.stderr)
    return 2
