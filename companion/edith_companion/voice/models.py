"""Voice model pins (`voice/models.lock.yaml`) and where the fetched files live (gitignored).

`./edith fetch voice` downloads and sha256-checks every `artifacts:` row into `models/voice/`.
Nothing here downloads: callers ask `missing()` and skip with its reason when files are absent.
"""

from __future__ import annotations

import hashlib
import os
from functools import cache
from pathlib import Path

import yaml

__all__ = ["LOCK", "lock", "repo_root", "moonshine_dir", "kokoro_files", "missing",
           "moonshine_model_sha", "engine_id"]

LOCK = Path(__file__).with_name("models.lock.yaml")


def repo_root() -> Path:
    env = os.environ.get("EDITH_ROOT")
    if env:
        return Path(env)
    here = Path(__file__).resolve()
    for p in here.parents:
        if (p / "edith").is_file() and (p / "pyproject.toml").is_file():
            return p
    return here.parents[3]


@cache
def lock() -> dict:
    return yaml.safe_load(LOCK.read_text())


def _artifact_paths(prefix: str) -> list[Path]:
    """Files that prove each artifact is present (an unpacked archive: its fetch marker)."""
    root = repo_root()
    out = []
    for a in lock()["artifacts"]:
        if a["name"].startswith(prefix):
            d = root / a["dest"]
            out.append(d.with_name(d.name + ".sha256") if a.get("unpack") else d)
    return out


def moonshine_dir() -> Path:
    return repo_root() / lock()["moonshine"]["dir"]


def kokoro_files() -> tuple[Path, Path]:
    d = repo_root() / lock()["kokoro"]["dir"]
    return d / "kokoro-v1.0.onnx", d / "voices-v1.0.bin"


def missing(which: str = "moonshine") -> str | None:
    """None when every pinned file of `which` (moonshine | kokoro | vosk) is present, else a
    reason."""
    gone = [p for p in _artifact_paths(which) if not p.is_file()]
    if gone:
        return (f"{len(gone)} pinned {which} file(s) missing under models/voice/ "
                f"(run ./edith fetch voice): {gone[0].name}")
    return None


@cache
def moonshine_model_sha() -> str:
    """Short digest of the pinned Moonshine file hashes (logged as `asr.model_sha`)."""
    hs = sorted(a["sha256"] for a in lock()["artifacts"] if a["name"].startswith("moonshine"))
    return hashlib.sha256("".join(hs).encode()).hexdigest()[:16]


def engine_id() -> str:
    m = lock()["moonshine"]
    return f"{m['package'].replace('==', '-')}/{m['model']}"
