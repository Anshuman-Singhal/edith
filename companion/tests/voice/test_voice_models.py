"""voice/models.lock.yaml: every file pinned with sha256 + license into gitignored models/voice/,
read by `./edith fetch voice`, matching the installed moonshine-voice (PLAN §3.2, C109)."""

from __future__ import annotations

import subprocess
from importlib import metadata

from edith_companion.voice import models
from edith_tools.fetch import TARGETS, load_lock

MOONSHINE_FILES = {"adapter.ort", "cross_kv.ort", "decoder_kv.ort", "encoder.ort",
                   "frontend.model.ort", "frontend.weights.ort", "streaming_config.json",
                   "tokenizer.bin"}


def test_fetch_target_reads_this_lock():
    rel, ws = TARGETS["voice"]
    assert ws == "C"
    assert (models.repo_root() / rel).resolve() == models.LOCK.resolve()


def test_every_artifact_pinned_and_gitignored():
    arts = load_lock(models.LOCK)               # the fetch engine's own validation
    assert {a["name"] for a in arts} >= {"kokoro_model", "kokoro_voices"}
    for a in arts:
        assert a["dest"].startswith("models/voice/") and a["license"]
        assert a["url"].startswith("https://")
    dests = [a["dest"] for a in arts]
    r = subprocess.run(["git", "check-ignore", *dests], cwd=models.repo_root(),
                       capture_output=True, text=True)
    assert set(r.stdout.split()) == set(dests)


def test_moonshine_rows_cover_the_model_and_match_the_package():
    lk = models.lock()
    ms = [a for a in lk["artifacts"] if a["name"].startswith("moonshine")]
    assert {a["dest"].rsplit("/", 1)[1] for a in ms} == MOONSHINE_FILES
    assert all(a["dest"].startswith(lk["moonshine"]["dir"] + "/") for a in ms)
    assert lk["moonshine"]["package"] == "moonshine-voice==0.1.6"
    assert metadata.version("moonshine-voice") == "0.1.6"
    assert lk["moonshine"]["model"] == "small-streaming-en"
    assert len(models.moonshine_model_sha()) == 16
    assert models.engine_id() == "moonshine-voice-0.1.6/small-streaming-en"


def test_three_kokoro_voices_and_babble_pinned():
    k = models.lock()["kokoro"]
    assert k["voices_used"] == ["af_heart", "am_michael", "bf_emma"]
    assert 4 <= len(k["babble_voices"]) <= 6 and not set(k["babble_voices"]) & set(k["voices_used"])


def test_d4_interim_lock_moved_here():
    assert not (models.repo_root() / "companion/tests/intent/capture.lock.yaml").exists()
