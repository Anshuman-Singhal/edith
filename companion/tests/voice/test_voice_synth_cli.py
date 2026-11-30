"""`python -m edith_companion.voice.synth` (dry run F6): the Mode C WAV maker."""

from __future__ import annotations

import numpy as np
from edith_companion.voice import synth


def test_missing_kokoro_is_a_clear_error(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(synth.models, "missing", lambda name: "2 pinned kokoro file(s) missing")
    assert synth.main(["confirm", "-o", str(tmp_path / "c.wav")]) == 1
    err = capsys.readouterr().err
    assert "Kokoro is not available" in err and "./edith fetch voice" in err
    assert not (tmp_path / "c.wav").exists()


def test_writes_a_padded_16k_wav(monkeypatch, tmp_path, capsys):
    class FakeTts:
        def say(self, text, voice):
            assert (text, voice) == ("drone one scout nai one", "am_michael")
            return (0.1 * np.sin(np.arange(8000) / 5)).astype(np.float32)

    monkeypatch.setattr(synth, "Tts", FakeTts)
    mixed = []
    monkeypatch.setattr(synth, "mix_snr", lambda x, snr, seed: mixed.append(snr) or x)
    out = tmp_path / "voice" / "scout.wav"
    assert synth.main(["drone one scout nai one", "-o", str(out), "--voice", "am_michael",
                       "--snr-db", "20"]) == 0
    assert mixed == [20.0]
    x = synth.read_wav(out)
    assert len(x) == 8000 + 2 * 4800                       # 300 ms lead and tail at 16 kHz
    assert "wrote" in capsys.readouterr().out
