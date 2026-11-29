"""`python -m edith_companion.voice.mic_demo`: guarded sounddevice import; WAV fallback."""

from __future__ import annotations

import pytest
from edith_companion.voice import mic_demo, synth


def test_no_sounddevice_needs_wav(monkeypatch, capsys):
    monkeypatch.setattr(mic_demo, "_sounddevice", lambda: (None, "PortAudio library not found"))
    monkeypatch.setattr(mic_demo.models, "missing", lambda which="moonshine": None)
    monkeypatch.setattr(mic_demo, "MoonshineEngine", lambda: object())
    assert mic_demo.main([]) == 2
    assert "pass --wav" in capsys.readouterr().err


def test_sounddevice_import_is_guarded():
    sd, why = mic_demo._sounddevice()
    assert (sd is None) == (why is not None)


@pytest.mark.needs_data
def test_wav_mode(engine, tts, tmp_path, capsys, monkeypatch):
    wav = tmp_path / "cmd.wav"
    synth.write_wav(wav, synth.pad(tts.say("drone one status", "af_heart")))
    monkeypatch.setattr(mic_demo, "MoonshineEngine", lambda: engine)
    assert mic_demo.main(["--wav", str(wav)]) == 0
    out = capsys.readouterr().out
    assert "FINAL" in out and "'query'" in out
