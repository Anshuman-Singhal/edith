"""Synthetic (≥400) and Moonshine-captured (≥150) utterance -> expected-intent fixtures."""

from __future__ import annotations

import pytest
from edith_companion.intent import interpret, summarize
from intent_fixtures import load_jsonl, parse_ctx

SYNTH = load_jsonl("synthetic.jsonl")
CAPT = load_jsonl("moonshine_captured.jsonl")


def test_synthetic_count_and_profiles():
    assert len(SYNTH) >= 400
    assert {r["profile"] for r in SYNTH} == {"spoken", "written"}
    assert sum(r["profile"] == "spoken" for r in SYNTH) >= 200
    assert sum(r["profile"] == "written" for r in SYNTH) >= 200


@pytest.mark.parametrize("row", SYNTH, ids=[r["id"] for r in SYNTH])
def test_synthetic(row):
    got = summarize(interpret(row["text"], row["profile"], parse_ctx()))
    assert got == row["expect"], row["text"]


def test_captured_count():
    if not CAPT:
        pytest.skip("moonshine_captured.jsonl absent: run tools/edith_tools/capture_asr.py")
    assert len(CAPT) >= 150
    assert all(r["engine"].startswith("moonshine") for r in CAPT)


@pytest.mark.parametrize("row", CAPT, ids=[r["id"] for r in CAPT])
def test_captured(row):
    got = summarize(interpret(row["asr_text"], "written", parse_ctx(), engine=row["engine"]))
    assert got == row["expect"], (row["tts_text"], row["asr_text"])
