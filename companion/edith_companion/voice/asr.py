"""`AsrEngine` API (PLAN §3.2) and the Moonshine engine (`moonshine-voice==0.1.6`,
`small-streaming-en`, pinned in `voice/models.lock.yaml`).

An engine opens one `AsrSession` per press. A session takes 16 kHz mono PCM in any chunking
(20 ms `audio.up` frames on the wire), may report partial text, and `finish()` returns every
line of the press in order (C101: Moonshine splits one press into several lines after a pause;
consumers join them, never read one line). Engines declare their normalizer profile (C66).

Engines are not thread-safe across sessions: `VoiceService` drives one engine from a single
worker thread. `MoonshineEngine` also serializes its own native calls with a lock.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

import numpy as np

from . import models

__all__ = ["SR", "FRAME_SAMPLES", "AsrResult", "AsrSession", "AsrEngine", "MoonshineEngine",
           "LazyEngine", "ScriptedEngine", "VoskVerifier", "pcm16_to_float", "float_to_pcm16"]

SR = 16_000
FRAME_SAMPLES = 320            # 20 ms
Profile = Literal["spoken", "written"]


def pcm16_to_float(pcm: bytes | np.ndarray) -> np.ndarray:
    a = np.frombuffer(pcm, dtype="<i2") if isinstance(pcm, bytes | bytearray | memoryview) \
        else np.asarray(pcm)
    if a.dtype.kind == "f":
        return a.astype(np.float32)
    return (a.astype(np.float32) / 32768.0).astype(np.float32)


def float_to_pcm16(x: np.ndarray) -> bytes:
    return (np.clip(np.asarray(x, np.float32), -1.0, 32767 / 32768) * 32768.0).astype("<i2").tobytes()


@dataclass
class AsrResult:
    """Everything the engine produced for one press."""

    lines: list[str]                      # every non-empty ASR line, in order
    conf: float | None = None             # None: the engine gives no confidence
    finalize_ms: float = 0.0              # wall ms spent in finish() (stop -> lines)
    audio_ms: float = 0.0                 # audio fed to the session
    partials: int = 0                     # engine-side partial updates seen

    @property
    def text(self) -> str:
        """Joined session text (C101)."""
        return " ".join(s.strip() for s in self.lines if s.strip())


class AsrSession(Protocol):
    def feed(self, pcm: bytes | np.ndarray) -> str | None:
        """Add audio (pcm_s16le bytes or float32 samples). Returns the current partial text when
        it changed, else None."""

    def finish(self) -> AsrResult: ...

    def close(self) -> None: ...


class AsrEngine(Protocol):
    name: str                 # logged as `utterance.engine`
    profile: Profile          # normalizer profile its text needs (C66)
    model_sha: str | None

    def open_session(self) -> AsrSession: ...


# ---------------------------------------------------------------------------- Moonshine
class _MoonshineSession:
    def __init__(self, eng: MoonshineEngine):
        self._eng = eng
        with eng._lock:
            self._stream = eng._tr.create_stream(update_interval=eng.update_interval)
            self._stream.add_listener(self._on_event)
            self._stream.start()
        self._lines: dict[int, str] = {}
        self._changed = False
        self._samples = 0
        self._partials = 0
        self._done = False

    def _on_event(self, ev) -> None:
        line = getattr(ev, "line", None)
        if line is None:
            return
        txt = (line.text or "").strip()
        if self._lines.get(line.line_id) != txt:
            self._lines[line.line_id] = txt
            self._changed = True

    def _joined(self) -> str:
        return " ".join(t for _, t in sorted(self._lines.items()) if t)

    def feed(self, pcm: bytes | np.ndarray) -> str | None:
        if self._done:
            return None
        x = pcm16_to_float(pcm)
        if not len(x):
            return None
        with self._eng._lock:
            self._stream.add_audio(x.tolist(), SR)
        self._samples += len(x)
        if self._changed:
            self._changed = False
            self._partials += 1
            return self._joined()
        return None

    def finish(self) -> AsrResult:
        t0 = time.perf_counter()
        with self._eng._lock:
            tr = self._stream.stop()
        ms = (time.perf_counter() - t0) * 1000.0
        self._done = True
        lines = [ln.text.strip() for ln in (tr.lines if tr is not None else [])
                 if ln.text and ln.text.strip()]
        self.close()
        return AsrResult(lines, None, ms, self._samples * 1000.0 / SR, self._partials)

    def close(self) -> None:
        s, self._stream = getattr(self, "_stream", None), None
        if s is not None:
            with self._eng._lock:
                s.close()


class MoonshineEngine:
    """Moonshine Small Streaming (written-form output, no confidence)."""

    profile: Profile = "written"

    def __init__(self, model_dir: str | Path | None = None, *, update_interval: float = 0.5):
        reason = models.missing("moonshine") if model_dir is None else None
        if reason:
            raise FileNotFoundError(reason)
        import moonshine_voice as mv

        arch = getattr(mv.ModelArch, models.lock()["moonshine"]["arch"])
        self.model_dir = Path(model_dir or models.moonshine_dir())
        self.update_interval = update_interval   # ≤2 Hz partials (C58)
        self._lock = threading.RLock()
        self._tr = mv.Transcriber(str(self.model_dir), arch, update_interval=update_interval)
        self.name = models.engine_id()
        self.model_sha = models.moonshine_model_sha()

    def open_session(self) -> _MoonshineSession:
        return _MoonshineSession(self)

    def transcribe(self, pcm: bytes | np.ndarray, *, chunk: int = FRAME_SAMPLES) -> AsrResult:
        """Stream a whole clip through a session in `chunk`-sample pieces (offline helper)."""
        x = pcm16_to_float(pcm)
        s = self.open_session()
        for i in range(0, len(x), chunk):
            s.feed(x[i:i + chunk])
        return s.finish()

    def close(self) -> None:
        tr, self._tr = getattr(self, "_tr", None), None
        if tr is not None:
            tr.close()


class LazyEngine:
    """An engine built on first use: `open_session()` (called on the VoiceService's ASR worker
    thread) loads it, so a companion that only ever sees headless `voice.text` never pays the
    model load (≈1 s, ~0.5 GB RSS). `preload()` loads it now on a background thread."""

    def __init__(self, factory, *, name: str, profile: Profile, model_sha: str | None = None):
        self._factory = factory
        self._eng = None
        self._lock = threading.Lock()
        self.name, self.profile, self.model_sha = name, profile, model_sha
        self.error: BaseException | None = None

    @classmethod
    def moonshine(cls) -> LazyEngine:
        return cls(MoonshineEngine, name=models.engine_id(), profile=MoonshineEngine.profile,
                   model_sha=models.moonshine_model_sha())

    @property
    def loaded(self) -> bool:
        return self._eng is not None

    def get(self):
        with self._lock:
            if self._eng is None:
                try:
                    self._eng = self._factory()
                except BaseException as e:
                    self.error = e
                    raise
                self.name = getattr(self._eng, "name", self.name)
                self.model_sha = getattr(self._eng, "model_sha", self.model_sha)
            return self._eng

    def preload(self, on_error=None) -> threading.Thread:
        """Load on a background thread; a failure is kept in `self.error` and, when given,
        passed to `on_error(exc)` (called on that thread)."""
        def run():
            try:
                self.get()
            except Exception as e:  # noqa: BLE001 - reported via on_error and self.error
                if on_error is not None:
                    on_error(e)
        t = threading.Thread(target=run, name="edith-asr-load", daemon=True)
        t.start()
        return t

    def open_session(self):
        return self.get().open_session()

    def close(self) -> None:
        if self._eng is not None and hasattr(self._eng, "close"):
            self._eng.close()


# ---------------------------------------------------------------------------- test double
@dataclass
class _ScriptedSession:
    eng: ScriptedEngine
    lines: list[str]
    samples: int = 0
    _emitted: int = field(default=0)

    def feed(self, pcm: bytes | np.ndarray) -> str | None:
        n = len(pcm) // 2 if isinstance(pcm, bytes | bytearray) else len(pcm)
        self.samples += n
        # reveal one more word every `words_every_ms` of audio
        words = " ".join(self.lines).split()
        k = min(len(words), int(self.samples * 1000 / SR // self.eng.words_every_ms))
        if k > self._emitted:
            self._emitted = k
            return " ".join(words[:k])
        return None

    def finish(self) -> AsrResult:
        return AsrResult(list(self.lines), self.eng.conf, 0.0, self.samples * 1000.0 / SR,
                         self._emitted)

    def close(self) -> None:
        pass


class ScriptedEngine:
    """Deterministic engine for tests without models: each session yields the next script
    entry (a list of lines). Audio content is ignored."""

    def __init__(self, scripts: list[list[str]], *, profile: Profile = "written",
                 conf: float | None = None, words_every_ms: int = 200):
        self.scripts = list(scripts)
        self.profile = profile
        self.conf = conf
        self.words_every_ms = words_every_ms
        self.name = "scripted"
        self.model_sha = None

    def open_session(self) -> _ScriptedSession:
        lines = self.scripts.pop(0) if self.scripts else []
        return _ScriptedSession(self, list(lines))


# ---------------------------------------------------------------------------- P1 verifier
class VoskVerifier:
    """Closed-grammar second opinion for rule 6 (C48 AND-agreement, P1; prototyped in D10a).
    `verify(pcm)` returns what `vosk==0.3.45` hears when it may only choose among the pinned
    grammar (confirm + decoys + "[unk]"); the press's `PressView.closed_grammar`."""

    def __init__(self, model_dir: str | Path | None = None, grammar: list[str] | None = None):
        reason = models.missing("vosk") if model_dir is None else None
        if reason:
            raise FileNotFoundError(reason)
        import json

        import vosk

        vosk.SetLogLevel(-1)
        cfg = models.lock()["vosk"]
        self._vosk = vosk
        self._model = vosk.Model(str(model_dir or models.repo_root() / cfg["model_dir"]))
        self._grammar = json.dumps(grammar or cfg["grammar"])
        self.name = cfg["package"].replace("==", "-")

    def verify(self, pcm: bytes | np.ndarray) -> str:
        import json

        b = float_to_pcm16(pcm16_to_float(pcm))
        r = self._vosk.KaldiRecognizer(self._model, SR, self._grammar)
        for i in range(0, len(b), 3200):
            r.AcceptWaveform(b[i:i + 3200])
        return json.loads(r.FinalResult()).get("text", "").strip()
