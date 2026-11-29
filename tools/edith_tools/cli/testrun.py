"""`./edith test <tier>` (PLAN §4.4). `unit` is Python only.

`voice` runs the model-dependent voice suites (`slow` / `needs_data`: the audio lure suite, the
L28 bar, the gazetteer, ASR) after `./edith fetch voice`; it fails if the models are absent,
since every suite would skip. CI runs it weekly (`.github/workflows/ci.yml`, job `voice`).
"""

from __future__ import annotations

import argparse
import os
import sys

from edith_tools.cli.util import repo_root, run

NOT_UNIT = "not (contract or integration or e2e or e2e_px4 or golden or lint or slow)"
PY_TIERS = {
    "unit": ["-m", NOT_UNIT, "--ignore=tests/lint", "--ignore=tests/e2e"],
    "contract": ["-m", "contract"],
    "integration": ["-m", "integration"],
    "e2e": ["-m", "e2e and not e2e_px4"],
    "e2e-px4": ["-m", "e2e_px4"],
    "lint": ["tests/lint"],
    "voice": ["-m", "slow or needs_data", "companion/tests/voice", "tools/tests/b/test_demo_voice.py"],
}
VOICE_MODELS = ("moonshine", "kokoro", "vosk")
ALL = ["lint", "unit", "contract", "integration", "golden", "e2e", "android"]
# Tiers that may legitimately collect no tests (pytest exit 5); every other tier must run some.
MAY_BE_EMPTY = {"e2e-px4": "PX4 SIH is approval-gated (D15)"}
NO_TESTS = 5


def _pytest(tier: str, args: list[str], env: dict) -> int:
    rc = run([sys.executable, "-m", "pytest", *args], cwd=repo_root(), env=env)
    if rc == NO_TESTS:
        if tier in MAY_BE_EMPTY:
            print(f"edith test {tier}: no tests collected (expected: {MAY_BE_EMPTY[tier]})")
            return 0
        print(f"edith test {tier}: no tests collected — a mistyped -k/-m or moved tests?",
              file=sys.stderr)
    return rc


def _glasses(sub: str) -> int:
    from edith_tools.cli.main import main as edith

    return edith(["glasses", sub])


def run_tier(tier: str, extra: list[str], env: dict) -> int:
    if tier == "lint":
        rc = run(["ruff", "check", "."], cwd=repo_root())
        if rc:
            return rc
        return _pytest(tier, [*PY_TIERS["lint"], *extra], env)
    if tier == "voice":
        from edith_companion.voice import models

        if gone := [why for w in VOICE_MODELS if (why := models.missing(w))]:
            print(f"edith test voice: run ./edith fetch voice first ({gone[0]})", file=sys.stderr)
            return 1
    if tier in PY_TIERS:
        return _pytest(tier, [*PY_TIERS[tier], *extra], env)
    if tier == "golden":
        return _glasses("golden")
    if tier == "android":
        return _glasses("test")
    print(f"edith test: unknown tier {tier!r}", file=sys.stderr)
    return 2


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="edith test")
    ap.add_argument("tier", choices=[*PY_TIERS, "golden", "android", "all"])
    ap.add_argument("--port-base", type=int, default=None,
                    help="base port for tests that open sockets (EDITH_PORT_BASE)")
    a, extra = ap.parse_known_args(argv)
    env = dict(os.environ)
    if a.port_base is not None:
        env["EDITH_PORT_BASE"] = str(a.port_base)
    if a.tier != "all":
        return run_tier(a.tier, extra, env)
    failed = []
    for t in ALL:
        print(f"=== edith test {t}", flush=True)
        if run_tier(t, extra, env):
            failed.append(t)
    print("edith test all:", "FAILED " + ", ".join(failed) if failed else "all tiers passed")
    return 1 if failed else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
