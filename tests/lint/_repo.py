"""Helpers shared by the repository lints."""

from __future__ import annotations

import subprocess
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]


def tracked_files() -> list[str]:
    """Files git tracks plus untracked-but-not-ignored ones (what a commit would add)."""
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT, capture_output=True, check=True,
    ).stdout.decode()
    return sorted({f for f in out.split("\0") if f and (ROOT / f).is_file()})


def match(path: str, glob: str) -> bool:
    return PurePosixPath(path).full_match(glob)

