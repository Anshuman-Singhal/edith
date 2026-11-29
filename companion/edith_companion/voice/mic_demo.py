"""Live demo: laptop mic (or a WAV) -> Moonshine -> D4 parse, printed as the HUD would see it.

    uv run python -m edith_companion.voice.mic_demo                 # mic, if sounddevice works
    uv run python -m edith_companion.voice.mic_demo --wav clip.wav  # no mic needed
    uv run python -m edith_companion.voice.mic_demo --wav clip.wav --url ws://HOST:7400/v1/ws

Mic mode is push-to-talk on Enter: Enter starts a press, Enter ends it. `sounddevice` is not a
project dependency (`uv pip install sounddevice` plus PortAudio); without it the demo says so
and needs `--wav`. With `--url` the audio goes to a running companion over the real WS protocol
(replay client) instead of the in-process engine.
"""

from __future__ import annotations

import argparse
import asyncio
import queue
import sys
import time
from pathlib import Path

import numpy as np

from . import models
from .asr import FRAME_SAMPLES, SR, MoonshineEngine
from .synth import read_wav, write_wav


def _sounddevice():
    try:
        import sounddevice as sd  # type: ignore[import-not-found]
    except (ImportError, OSError) as e:   # OSError: PortAudio library not found
        return None, str(e)
    return sd, None


def _parse(text: str, profile: str):
    from edith_companion.intent import Gazetteer, ParseContext, interpret, summarize
    from edith_companion.safety.confirm_rule import is_confirm_text

    from .suites import scenario_gazetteer

    try:
        gz = Gazetteer(scenario_gazetteer())
    except OSError:
        gz = Gazetteer()
    s = summarize(interpret(text, profile, ParseContext(gazetteer=gz, heading_snapshot_deg=0.0)))
    return s, is_confirm_text(text)


def _show(lines: list[str], latency_ms: float, profile: str) -> None:
    text = " ".join(lines)
    s, conf = _parse(text, profile)
    print(f"\n  FINAL  {text!r}   ({len(lines)} line(s), {latency_ms:.0f} ms after release)")
    print(f"  PARSE  {s}")
    print(f"  CONFIRM-WORD {'yes' if conf else 'no'} (exact joined text; card/lockout rules apply live)")


def run_local(eng: MoonshineEngine, pcm: np.ndarray) -> None:
    s = eng.open_session()
    for i in range(0, len(pcm), FRAME_SAMPLES):
        if (p := s.feed(pcm[i:i + FRAME_SAMPLES])) is not None:
            print(f"\r  partial: {p[-70:]:<70}", end="", flush=True)
    r = s.finish()
    _show(r.lines, r.finalize_ms, eng.profile)


def run_remote(url: str, token: str, pcm: np.ndarray) -> None:
    from .replay import ReplayClient

    async def go():
        async with ReplayClient(url, token=token) as c:
            r = await c.press(pcm, realtime=True)
        for p in r.partials:
            print(f"  partial: {p}")
        print(f"\n  FINAL  {r.final_text!r}   ({r.up_to_final_ms or 0:.0f} ms ptt_up -> final)")

    asyncio.run(go())


def mic_loop(sd, eng: MoonshineEngine | None, url: str | None, token: str,
             save: Path | None) -> int:
    print("Push-to-talk: press Enter to start talking, Enter again to stop. Ctrl-C quits.")
    n = 0
    while True:
        try:
            input("\n[idle] Enter to talk > ")
        except (EOFError, KeyboardInterrupt):
            return 0
        q: queue.Queue = queue.Queue()

        def cb(indata, frames, t, status):  # noqa: ARG001 - sounddevice callback signature
            q.put(indata[:, 0].copy())

        stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32",
                                blocksize=FRAME_SAMPLES, callback=cb)
        sess = eng.open_session() if eng is not None else None
        got: list[np.ndarray] = []
        stop = {"v": False}

        def wait_enter():
            try:
                input("[talking] Enter to stop > ")
            except (EOFError, KeyboardInterrupt):
                pass
            stop["v"] = True

        import threading

        th = threading.Thread(target=wait_enter, daemon=True)
        with stream:
            th.start()
            while not stop["v"]:
                try:
                    blk = q.get(timeout=0.05)
                except queue.Empty:
                    continue
                got.append(blk)
                if sess is not None and (p := sess.feed(blk)) is not None:
                    print(f"\r  partial: {p[-70:]:<70}", end="", flush=True)
            time.sleep(0.15)                          # the 150 ms tail (PLAN §3.2)
            while not q.empty():
                got.append(q.get_nowait())
                if sess is not None:
                    sess.feed(got[-1])
        pcm = np.concatenate(got) if got else np.zeros(0, np.float32)
        if save is not None:
            n += 1
            out = save.with_name(f"{save.stem}-{n:02d}{save.suffix or '.wav'}")
            write_wav(out, pcm)
            print(f"  saved {out}")
        if sess is not None:
            r = sess.finish()
            _show(r.lines, r.finalize_ms, eng.profile)
        else:
            run_remote(url, token, pcm)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--wav", type=Path, help="read this WAV instead of the mic")
    ap.add_argument("--url", help="send to a running companion (ws://HOST:7400/v1/ws)")
    ap.add_argument("--token", default="dev")
    ap.add_argument("--save", type=Path, help="mic mode: also save each press as a WAV")
    a = ap.parse_args(argv)
    eng = None
    if a.url is None:
        if (why := models.missing("moonshine")):
            print(why, file=sys.stderr)
            return 2
        eng = MoonshineEngine()
    if a.wav is not None:
        pcm = read_wav(a.wav)
        if eng is not None:
            run_local(eng, pcm)
        else:
            run_remote(a.url, a.token, pcm)
        return 0
    sd, why = _sounddevice()
    if sd is None:
        print(f"mic unavailable ({why}); install `sounddevice` + PortAudio, or pass --wav",
              file=sys.stderr)
        return 2
    return mic_loop(sd, eng, a.url, a.token, a.save)


if __name__ == "__main__":
    raise SystemExit(main())
