"""Test/eval audio (voice §6): Kokoro TTS clips, procedural pink noise, Kokoro babble, SNR mix.

Kokoro-82M runs through `kokoro-onnx` with the files pinned in `voice/models.lock.yaml`.
Clips are cached as 16 kHz mono WAVs under gitignored `runs/voice/tts/` (no audio in git).
No fetch beyond `./edith fetch voice` (C109): noise is procedural, babble is Kokoro.
"""

from __future__ import annotations

import hashlib
import io
import wave
from functools import cache
from pathlib import Path

import numpy as np

from . import models
from .asr import SR

__all__ = ["Tts", "read_wav", "write_wav", "wav_bytes", "pink_noise", "babble", "mix_snr",
           "speech_rms", "pad", "concat", "cache_dir", "BABBLE_TEXT"]

# Neutral talk for babble: deliberately free of "confirm" and its confusables.
BABBLE_TEXT = [
    "The weather turned cold before the trucks came back from the river road.",
    "We should check the water supply and the spare batteries after lunch.",
    "My brother said the bridge on the north side was closed all week.",
    "Bring the blue bag and the map, the old one with the coffee stain.",
    "Nobody knew why the generator kept stopping around midnight.",
    "The farmer moved the cattle to the east pasture this morning.",
    "I think the radio needs new antennas, the signal was weak yesterday.",
    "Tell the kitchen we need forty plates and more bread for tonight.",
]


def cache_dir() -> Path:
    d = models.repo_root() / "runs" / "voice" / "tts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _resample(x: np.ndarray, sr: int, to: int = SR) -> np.ndarray:
    x = np.asarray(x, dtype=np.float32)
    if sr == to:
        return x
    n = int(round(len(x) * to / sr))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


def write_wav(path: Path, x: np.ndarray, sr: int = SR) -> None:
    path.write_bytes(wav_bytes(x, sr))


def wav_bytes(x: np.ndarray, sr: int = SR) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(x, -1.0, 32767 / 32768) * 32768.0).astype("<i2").tobytes())
    return buf.getvalue()


def read_wav(path: str | Path) -> np.ndarray:
    """Any PCM16 WAV -> float32 mono 16 kHz."""
    with wave.open(str(path), "rb") as w:
        sr, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if sw != 2:
        raise ValueError(f"{path}: only 16-bit PCM WAV is supported (got {8 * sw}-bit)")
    x = np.frombuffer(raw, "<i2").astype(np.float32) / 32768.0
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return _resample(x, sr)


class Tts:
    """Kokoro TTS with an on-disk clip cache."""

    def __init__(self):
        reason = models.missing("kokoro")
        if reason:
            raise FileNotFoundError(reason)
        self._k = None

    def _kokoro(self):
        if self._k is None:
            from kokoro_onnx import Kokoro

            m, v = models.kokoro_files()
            self._k = Kokoro(str(m), str(v))
        return self._k

    def say(self, text: str, voice: str, speed: float = 1.0) -> np.ndarray:
        key = hashlib.sha256(f"kokoro-v1.0|{voice}|{speed:.3f}|{text}".encode()).hexdigest()[:20]
        p = cache_dir() / f"{voice}-{key}.wav"
        if p.is_file():
            return read_wav(p)
        lang = "en-gb" if voice.startswith("b") else "en-us"
        audio, sr = self._kokoro().create(text, voice=voice, speed=speed, lang=lang)
        x = _resample(np.asarray(audio, np.float32), sr)
        write_wav(p, x)
        return x


def pad(x: np.ndarray, lead_ms: int = 300, tail_ms: int = 300) -> np.ndarray:
    return np.concatenate([np.zeros(SR * lead_ms // 1000, np.float32), x,
                           np.zeros(SR * tail_ms // 1000, np.float32)]).astype(np.float32)


def concat(*parts: np.ndarray, gap_ms: int = 0) -> np.ndarray:
    gap = np.zeros(SR * gap_ms // 1000, np.float32)
    out: list[np.ndarray] = []
    for i, p in enumerate(parts):
        if i:
            out.append(gap)
        out.append(np.asarray(p, np.float32))
    return np.concatenate(out).astype(np.float32)


def pink_noise(n: int, seed: int) -> np.ndarray:
    """1/f noise by spectral shaping of seeded white noise, unit RMS."""
    rng = np.random.default_rng(seed)
    spec = np.fft.rfft(rng.standard_normal(n))
    f = np.arange(len(spec), dtype=np.float64)
    f[0] = 1.0
    x = np.fft.irfft(spec / np.sqrt(f), n)
    return (x / (np.sqrt(np.mean(x ** 2)) + 1e-12)).astype(np.float32)


@cache
def _babble_bed(voices: tuple[str, ...]) -> np.ndarray:
    tts = Tts()
    tracks = []
    for i, v in enumerate(voices):
        lines = [BABBLE_TEXT[(i + j) % len(BABBLE_TEXT)] for j in range(3)]
        tracks.append(np.concatenate([tts.say(t, v) for t in lines]))
    n = max(len(t) for t in tracks)
    bed = np.zeros(n, np.float32)
    for i, t in enumerate(tracks):
        bed += np.roll(np.pad(t, (0, n - len(t))), i * SR // 3)
    return (bed / (np.sqrt(np.mean(bed ** 2)) + 1e-12)).astype(np.float32)


def babble(n: int, seed: int, voices: tuple[str, ...] | None = None) -> np.ndarray:
    """Babble mixed from 4–6 Kokoro voices (voice §6), unit RMS, random seeded offset."""
    voices = tuple(voices or models.lock()["kokoro"]["babble_voices"])
    bed = _babble_bed(voices)
    off = int(np.random.default_rng(seed).integers(0, len(bed)))
    reps = int(np.ceil((n + off) / len(bed))) + 1
    return np.tile(bed, reps)[off:off + n].copy()


def speech_rms(x: np.ndarray) -> float:
    """RMS over the active part (20 ms frames within 30 dB of the loudest)."""
    f = len(x) // 320
    if f == 0:
        return float(np.sqrt(np.mean(x ** 2)) + 1e-12)
    e = np.sqrt(np.mean(x[: f * 320].reshape(f, 320) ** 2, axis=1))
    act = e[e > e.max() * 10 ** (-30 / 20)]
    return float(np.sqrt(np.mean(act ** 2)) + 1e-12)


def mix_snr(speech: np.ndarray, snr_db: float | None, seed: int,
            babble_share: float = 0.5) -> np.ndarray:
    """Speech + (pink ⊕ babble) noise at `snr_db` (None = clean). Peak-limited to ±1."""
    if snr_db is None:
        return speech.astype(np.float32)
    n = len(speech)
    noise = (np.sqrt(1 - babble_share) * pink_noise(n, seed)
             + np.sqrt(babble_share) * babble(n, seed))
    noise /= np.sqrt(np.mean(noise ** 2)) + 1e-12
    y = speech + noise * speech_rms(speech) * 10 ** (-snr_db / 20)
    peak = float(np.max(np.abs(y)))
    return (y / peak * 0.98 if peak > 0.98 else y).astype(np.float32)


def main(argv: list[str] | None = None) -> int:
    """`python -m edith_companion.voice.synth "drone one scout nai one" -o runs/voice/scout.wav
    [--voice af_heart] [--snr-db N]`: one padded 16 kHz WAV for the Mode C demo (`--wav`)."""
    import argparse
    import sys

    ap = argparse.ArgumentParser(prog="python -m edith_companion.voice.synth",
                                 description="Speak TEXT with Kokoro into a 16 kHz mono WAV "
                                             "(300 ms lead and tail), optionally mixed with "
                                             "pink+babble noise at --snr-db.")
    ap.add_argument("text")
    ap.add_argument("-o", "--out", required=True, type=Path)
    ap.add_argument("--voice", default="af_heart", help="a Kokoro voice (af_heart, am_michael, "
                                                         "bf_emma, ...)")
    ap.add_argument("--snr-db", type=float, default=None, help="noise mix SNR (default clean)")
    ap.add_argument("--seed", type=int, default=0, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    try:
        tts = Tts()
    except FileNotFoundError as e:
        print(f"synth: Kokoro is not available: {e}\nRun ./edith fetch voice first.",
              file=sys.stderr)
        return 1
    try:
        x = mix_snr(pad(tts.say(a.text, a.voice)), a.snr_db, a.seed)
    except Exception as e:  # noqa: BLE001 - e.g. an unknown voice name
        print(f"synth: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    a.out.parent.mkdir(parents=True, exist_ok=True)
    write_wav(a.out, x)
    snr = "clean" if a.snr_db is None else f"{a.snr_db:g} dB SNR"
    print(f"wrote {a.out} ({len(x) / SR:.2f} s, {a.voice}, {snr})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
