"""The repository root, found one way for every package (honours `EDITH_ROOT`)."""

from __future__ import annotations

import os
from pathlib import Path

__all__ = ["repo_root"]


def repo_root() -> Path:
    """`EDITH_ROOT`, else the nearest parent of this file holding the `edith` shim and the
    workspace `pyproject.toml`, else the current directory."""
    env = os.environ.get("EDITH_ROOT")
    if env:
        return Path(env).resolve()
    for parent in Path(__file__).resolve().parents:
        if (parent / "edith").is_file() and (parent / "pyproject.toml").is_file():
            return parent
    return Path.cwd()
