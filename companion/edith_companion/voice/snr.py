"""Per-press SNR estimate for the L28 noise gate (voice §7.2).

The estimate uses only the press audio (pre-roll included) and never a clean reference, so it
runs the same way live and in the suites:

1. Split the press into 20 ms frames (320 samples) and take each frame's power
   `p = mean(x²)` (float PCM, full scale = 1). Frames the VoiceService filled in for wire gaps
   are left out, and so is **every** frame of digital silence or near-silence (< `SILENT`,
   −80 dBFS), wherever it is in the press: mic warm-up zeros, an underrun or dropout mid-press,
   zeros at the close. Those must never become the noise floor, or a 0 dB press would read
   60 dB (review SAF-9, R2-3).
   A press with fewer than `MIN_VOICED` frames (0.5 s) above `SILENT` is unknown and gives
   `SNR_MIN_DB`, so its voice confirm is refused (touch still confirms).
2. **Noise floor** `N = NOISE_K · mean(lowest NOISE_Q of the frame powers)`. A PTT press
   starts with ≥300 ms of pre-roll from finger DOWN (C46) and ends with the 150 ms tail, so the
   quietest fifth of the frames is noise only. `NOISE_K` corrects for the low tail of a
   fluctuating noise (babble, pink) having less power than its mean.
3. **Speech power** `S = mean(p over the frames above ACTIVE_DB over N) − N`.
4. `snr_db = 10·log10(S / N)`, clipped to [`SNR_MIN_DB`, `SNR_MAX_DB`]. No active frame (or
   `S ≤ 0`) gives `SNR_MIN_DB`, so a press that is all noise is refused, never passed.

Calibration (`python -m edith_companion.voice.snr`): against the D10a synth mixes
(`synth.mix_snr`: pink ⊕ six-voice Kokoro babble at equal power, scaled to the active-speech
RMS), on the suite's controls and lures × 3 voices × seeds. Results are in voice §7.2.
Because the estimate scatters around the mix SNR, about half of the presses mixed at exactly
10 dB fall under the 10 dB gate; that is the price of the gate (L28), and the suite reports it.
"""

from __future__ import annotations

import numpy as np

__all__ = ["FRAME", "SILENT", "MIN_VOICED", "NOISE_Q", "NOISE_K", "ACTIVE_DB", "SNR_MIN_DB", "SNR_MAX_DB",
           "GATE_DB", "frame_powers", "estimate_snr_db", "SnrMeter"]

FRAME = 320                 # 20 ms at 16 kHz
SILENT = 1e-8               # −80 dBFS: digital silence / near-silence, never noise (R2-3)
MIN_VOICED = 25             # frames (0.5 s) above SILENT, or the press SNR is unknown (refused)
NOISE_Q = 0.2
NOISE_K = 2.3               # calibrated: median error ≈ 0 at the 10 dB gate (voice §7.2)
ACTIVE_DB = 3.0
SNR_MIN_DB = -20.0
SNR_MAX_DB = 60.0
GATE_DB = 10.0              # L28: voice confirm refused below this estimate


def frame_powers(x: np.ndarray | bytes) -> np.ndarray:
    """Per-20 ms-frame power of float32 or pcm_s16le audio (a trailing partial frame counts)."""
    if isinstance(x, bytes | bytearray | memoryview):
        a = np.frombuffer(x, dtype="<i2").astype(np.float32) / 32768.0
    else:
        a = np.asarray(x, dtype=np.float32)
    if a.size == 0:
        return np.zeros(0, np.float64)
    n = -(-a.size // FRAME)
    pad = np.zeros(n * FRAME, np.float32)
    pad[:a.size] = a
    f = pad.reshape(n, FRAME).astype(np.float64)
    p = np.mean(f * f, axis=1)
    if a.size % FRAME:                       # the partial frame: mean over its real samples
        k = a.size % FRAME
        p[-1] = float(np.mean(f[-1, :k] ** 2))
    return p


def estimate_snr_db(powers: np.ndarray | list[float]) -> float | None:
    """SNR (dB) of one press from its frame powers; None when there is no audio."""
    p = np.asarray(powers, dtype=np.float64)
    if p.size == 0:
        return None
    p = p[p >= SILENT]                       # silence anywhere is not noise (SAF-9, R2-3)
    if p.size < MIN_VOICED:
        return SNR_MIN_DB                    # too little audio to judge: refuse
    s = np.sort(p)
    k = max(1, int(np.floor(NOISE_Q * s.size)))
    noise = NOISE_K * float(np.mean(s[:k]))
    act = p[p > noise * 10 ** (ACTIVE_DB / 10)]
    if act.size == 0:
        return SNR_MIN_DB
    sig = float(np.mean(act)) - noise
    if sig <= 0:
        return SNR_MIN_DB
    return float(np.clip(10 * np.log10(sig / noise), SNR_MIN_DB, SNR_MAX_DB))


class SnrMeter:
    """Running per-press accumulator: `add(pcm)` per received frame, `.snr_db` at the end."""

    __slots__ = ("_p",)

    def __init__(self) -> None:
        self._p: list[float] = []

    def add(self, pcm: bytes | np.ndarray) -> None:
        self._p.extend(frame_powers(pcm).tolist())

    @property
    def frames(self) -> int:
        return len(self._p)

    @property
    def snr_db(self) -> float | None:
        return estimate_snr_db(self._p)


def _calibrate() -> None:  # pragma: no cover - needs Kokoro; run by hand, results in voice §7.2
    import json

    from . import synth
    from .suites import LURES, VOICES, _seed

    tts = synth.Tts()
    texts = ["confirm"] + [t for _, t in LURES[::3]]
    rows: dict[float, list[float]] = {}
    for v in VOICES:
        for t in texts:
            clean = synth.pad(tts.say(t, v))
            for snr in (20.0, 15.0, 10.0, 5.0, 0.0):
                for s in range(2):
                    x = synth.mix_snr(clean, snr, _seed("cal", v, t, snr, s))
                    rows.setdefault(snr, []).append(estimate_snr_db(frame_powers(x)) - snr)
            rows.setdefault(-1.0, []).append(estimate_snr_db(frame_powers(clean)))
    out = {}
    for snr, e in sorted(rows.items()):
        a = np.asarray(e)
        if snr < 0:
            out["clean_estimate_min"] = round(float(a.min()), 1)
            continue
        out[f"{snr:g}dB"] = {"n": int(a.size), "bias_median": round(float(np.median(a)), 2),
                             "p10": round(float(np.percentile(a, 10)), 2),
                             "p90": round(float(np.percentile(a, 90)), 2),
                             "below_gate": round(float(np.mean(a + snr < GATE_DB)), 3)}
    print(json.dumps({"NOISE_Q": NOISE_Q, "NOISE_K": NOISE_K, "ACTIVE_DB": ACTIVE_DB, **out},
                     indent=1))


if __name__ == "__main__":  # pragma: no cover
    _calibrate()
