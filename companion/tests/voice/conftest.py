"""Fixtures for the D10a voice tests. Model-dependent tests are marked `needs_data` and skip
with the reason when `./edith fetch voice` has not been run."""

from __future__ import annotations

import pytest
from edith_companion.voice import models


def _need(*which: str) -> None:
    for w in which:
        if (why := models.missing(w)):
            pytest.skip(why)


@pytest.fixture(scope="session")
def engine():
    _need("moonshine")
    from edith_companion.voice.asr import MoonshineEngine

    eng = MoonshineEngine()
    yield eng
    eng.close()


@pytest.fixture(scope="session")
def tts():
    _need("kokoro")
    from edith_companion.voice.synth import Tts

    return Tts()


@pytest.fixture(scope="session")
def runs_dir():
    d = models.repo_root() / "runs" / "voice"
    d.mkdir(parents=True, exist_ok=True)
    return d
