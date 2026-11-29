"""L28 press-SNR estimator (`voice/snr.py`): properties on synthetic audio (no models), plus
the calibration against the D10a synth mixes when Kokoro is present."""

from __future__ import annotations

import numpy as np
import pytest
from edith_companion.voice import snr as S
from hypothesis import given, settings
from hypothesis import strategies as st

SR = 16_000


def _burst(speech_s: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    t = np.arange(int(speech_s * SR)) / SR
    f0 = 110 + 60 * rng.random()
    sp = sum(np.sin(2 * np.pi * f0 * k * t + rng.random() * 6) / k for k in range(1, 8))
    return (0.1 * sp * (0.003 + np.sin(3 * np.pi * t / speech_s) ** 2)).astype(np.float32)  # 3 syllables


def _press(snr_db: float, seed: int, speech_s: float = 0.6, lead_s: float = 0.3,
           tail_s: float = 0.3) -> np.ndarray:
    """Pre-roll noise, a voiced burst (harmonics with a syllable envelope), tail noise; the
    speech power is set over the burst, the noise is white at a fixed level."""
    rng = np.random.default_rng(seed)
    n_sp = int(speech_s * SR)
    t = np.arange(n_sp) / SR
    f0 = 110 + 60 * rng.random()
    sp = sum(np.sin(2 * np.pi * f0 * k * t + rng.random() * 6) / k for k in range(1, 8))
    sp *= 0.6 + 0.4 * np.sin(np.pi * t / speech_s) ** 2
    noise = rng.standard_normal(int((lead_s + speech_s + tail_s) * SR)) * 0.01
    sp *= np.sqrt(np.mean(noise ** 2) * 10 ** (snr_db / 10) / np.mean(sp ** 2))
    x = noise.copy()
    i = int(lead_s * SR)
    x[i:i + n_sp] += sp
    return x.astype(np.float32)


def test_clean_speech_padded_with_digital_silence_passes():
    """Zero padding is not noise (R2-3): clean speech is judged on its own quiet frames."""
    x = np.zeros(2 * SR, np.float32)
    x[8000:8000 + int(0.6 * SR)] = _burst(0.6, 5)
    assert S.estimate_snr_db(S.frame_powers(x)) >= S.GATE_DB + 5


def test_too_few_voiced_frames_is_unknown_and_refused():
    """R2-3: under 0.5 s above −80 dBFS the noise floor cannot be judged: SNR_MIN_DB."""
    x = np.zeros(SR, np.float32)
    x[5000:9000] = 0.3 * np.sin(np.arange(4000) / 7)          # 0.25 s of tone in zeros
    assert S.estimate_snr_db(S.frame_powers(x)) == S.SNR_MIN_DB
    assert S.estimate_snr_db([1e-3] * (S.MIN_VOICED - 1) + [0.0] * 50) == S.SNR_MIN_DB


def test_noise_only_is_refused():
    x = (np.random.default_rng(1).standard_normal(SR) * 0.05).astype(np.float32)
    assert S.estimate_snr_db(S.frame_powers(x)) < S.GATE_DB


def test_empty_is_none_and_meter_matches():
    assert S.estimate_snr_db([]) is None
    m = S.SnrMeter()
    assert m.snr_db is None
    x = _press(12.0, 3)
    pcm = (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()
    for i in range(0, len(pcm), 640):
        m.add(pcm[i:i + 640])
    assert m.frames == -(-len(x) // 320)
    assert abs(m.snr_db - S.estimate_snr_db(S.frame_powers(x))) < 0.2


@settings(max_examples=40, deadline=None)
@given(st.floats(min_value=0, max_value=25), st.integers(0, 10_000))
def test_stationary_noise_reads_low_never_high(snr, seed):
    """`NOISE_K` is calibrated on fluctuating noise (babble ⊕ pink), so on stationary white
    noise the estimate reads 3–5 dB LOW (more presses refused, the safe side, L26) and never
    more than 1 dB high (voice §7.2)."""
    est = S.estimate_snr_db(S.frame_powers(_press(snr, seed)))
    assert est <= snr + 1.0, (snr, est)
    if snr >= 5:
        assert est >= snr - 5.0, (snr, est)


@settings(max_examples=30, deadline=None)
@given(st.floats(min_value=-10, max_value=25), st.integers(0, 10_000),
       st.floats(min_value=0.05, max_value=20))
def test_gain_invariant(snr, seed, gain):
    x = _press(snr, seed)
    a = S.estimate_snr_db(S.frame_powers(x))
    b = S.estimate_snr_db(S.frame_powers(np.clip(x * min(gain, 0.9 / np.abs(x).max()), -1, 1)))
    assert abs(a - b) < 0.5


@settings(max_examples=30, deadline=None)
@given(st.integers(0, 10_000))
def test_monotone_in_snr(seed):
    e = [S.estimate_snr_db(S.frame_powers(_press(s, seed))) for s in (0.0, 10.0, 20.0)]
    assert e[0] < e[1] < e[2]


def test_gap_fill_frames_do_not_count():
    """VoiceService fills wire gaps with silence; those frames never reach the meter."""
    import asyncio

    from edith_common.models import VoiceSessionStart
    from edith_companion.voice.asr import ScriptedEngine
    from edith_companion.voice.service import VoiceService

    x = _press(4.0, 7)
    pcm = (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()
    frames = [pcm[i:i + 640] for i in range(0, len(pcm) - 639, 640)]

    async def go():
        svc = VoiceService(ScriptedEngine([["Confirm."]]), lambda k, b: None, tail_ms=0)
        svc.start_session(VoiceSessionStart(session_id="s", trigger="ptt"))
        for i, fr in enumerate(frames):
            if i % 3 == 0:                       # every third frame lost: 2-frame gaps
                continue
            svc.audio_frame({"stream": "audio.up", "seq": i, "codec": "pcm_s16le", "sr": SR,
                             "ch": 1}, fr)
        svc.press_end()
        r = await svc.wait_final("s")
        await svc.close()
        return r

    r = asyncio.run(go())
    assert r.gap_filled > 0 and r.snr_db is not None and r.snr_db < S.GATE_DB


@pytest.mark.needs_data
def test_calibrated_on_d10a_mixes(tts):
    """Median error at the 10 dB gate within ±1 dB on the suite's own mixes (voice §7.2)."""
    from edith_companion.voice import synth
    from edith_companion.voice.suites import VOICES, _seed

    err = {10.0: [], 5.0: [], 20.0: []}
    for v in VOICES:
        for t in ("confirm", "confer", "confirm, over"):
            clean = synth.pad(tts.say(t, v))
            # zero padding is not noise (R2-3): clean speech reads on its own quiet frames
            assert S.estimate_snr_db(S.frame_powers(clean)) >= S.GATE_DB + 5
            for snr in err:
                x = synth.mix_snr(clean, snr, _seed("t", v, t, snr))
                err[snr].append(S.estimate_snr_db(S.frame_powers(x)) - snr)
    assert abs(float(np.median(err[10.0]))) < 1.0, err
    assert max(e + 5 for e in err[5.0]) < S.GATE_DB          # 5 dB presses are all gated
    assert min(e + 20 for e in err[20.0]) > S.GATE_DB        # 20 dB presses all pass


def test_leading_digital_silence_never_inflates_the_estimate():
    """SAF-9: mic warm-up zeros at the start of a press must not become the noise floor."""
    rng = np.random.default_rng(0)
    noise = list(rng.uniform(0.9e-3, 1.1e-3, 40))      # 0.8 s of babble
    speech = list(rng.uniform(1.8e-3, 2.2e-3, 30))     # speech + noise ≈ 0 dB
    base = S.estimate_snr_db(noise + speech)
    for z in (5, 10, 20, 40):
        assert S.estimate_snr_db([0.0] * z + noise + speech) < S.GATE_DB, z
        assert abs(S.estimate_snr_db([0.0] * z + noise + speech) - base) < 0.01
    assert S.estimate_snr_db([0.0] * 20) == S.SNR_MIN_DB


# R2-3: digital silence or near-silence (< −80 dBFS) anywhere in the press, not only leading
_NOISE = list(np.random.default_rng(0).uniform(0.9e-3, 1.1e-3, 40))     # 0.8 s of babble
_SPEECH = list(np.random.default_rng(1).uniform(1.8e-3, 2.2e-3, 30))   # speech + noise ≈ 0 dB


@pytest.mark.parametrize("case", ["leading", "click_then_zeros", "trailing", "mid", "near_silent",
                                  "intermittent"])
def test_silence_anywhere_never_inflates_a_0db_press(case):
    z = [0.0] * 20
    press = {"leading": z + _NOISE + _SPEECH,
             "click_then_zeros": _NOISE[:1] + z + _NOISE + _SPEECH,
             "trailing": _NOISE + _SPEECH + z,
             "mid": _NOISE[:20] + z + _NOISE[20:] + _SPEECH,
             "near_silent": [3e-9] * 20 + _NOISE + _SPEECH,           # −85 dBFS warm-up
             "intermittent": [0.0, 1e-3] * 10 + _NOISE + _SPEECH}[case]
    assert S.estimate_snr_db(press) < S.GATE_DB, case


@settings(max_examples=200, deadline=None)
@given(st.lists(st.tuples(st.integers(0, 70), st.integers(1, 40),
                          st.sampled_from([0.0, 1e-10, 1e-9, 3e-9, 9.9e-9])),
                min_size=1, max_size=5))
def test_random_silence_placement_never_passes_a_0db_press(runs):
    """Property (R2-3): runs of (near-)digital silence inserted anywhere, any length, never lift
    a 0 dB press over the L28 gate."""
    p = list(_NOISE + _SPEECH)
    for at, n, lvl in runs:
        p[at:at] = [lvl] * n
    assert S.estimate_snr_db(p) < S.GATE_DB


@settings(max_examples=60, deadline=None)
@given(st.integers(0, 10_000), st.lists(st.tuples(st.floats(0, 1), st.integers(1, 15)),
                                        max_size=3))
def test_random_silence_placement_keeps_a_20db_press_passing(seed, runs):
    """…and a dropout of silence anywhere never makes a clean (20 dB) press fail the gate."""
    p = list(S.frame_powers(_press(20.0, seed)))
    for at, n in runs:
        i = int(at * len(p))
        p[i:i] = [0.0] * n
    assert S.estimate_snr_db(p) >= S.GATE_DB
