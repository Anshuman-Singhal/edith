"""`VoiceService`: binary `audio.up` frames of one glasses connection -> ASR sessions ->
`voice.partial` (≤2 Hz, C58) and one `voice.final` per press (interfaces §3, PLAN §3.2).

Wiring (the gateway side lives in `world/wiring.py`):

    svc = VoiceService(MoonshineEngine(), emit=send_down, clock=clock,
                       on_final=safety_sink(core, parse_ctx))
    voice.session.start  -> svc.start_session(body)
    binary audio.up      -> svc.audio_frame(header, payload)   (or svc.audio(raw_ws_bytes))
    input.event ptt_up / bt_ptt_up -> svc.press_end()
    voice.session.stop   -> svc.stop_session(body)
    glasses disconnect   -> svc.reset()

These are plain (non-blocking) calls for sync bus callbacks; they need a running event loop.
`await svc.on_session_start(...)`, `on_audio`, `on_audio_frame`, `on_press_end`,
`on_session_stop` are the same as coroutines.

Per press: frames are taken in `seq` order (duplicates and late frames dropped, short gaps
filled with silence), pre-roll frames (`preroll: true`, from finger DOWN, C46) are part of the
session, the press ends at `ptt_up`/session stop plus a 150 ms tail, and `finish()` returns
every ASR line. The final carries the joined session text (C101); `on_final` gets the lines
and the press SNR estimate (`SessionResult.snr_db`, `voice/snr.py`; the L28 voice-confirm gate:
received frames only, wire-gap fill excluded). `on_final` (the safety core) runs first; the
downlink `voice.final`/`voice.partial` are sent fire-and-forget, so a client that stops reading
never delays a spoken STOP (review SAF-4).
A `voice.session.stop` whose `reason` is not a submitting one (`confirm_rule.SUBMIT_REASONS`:
second finger, slide, system cancel, wear change, pause, ...) aborts the press: the ASR session
is finalized at once and its result is marked `aborted` (GLS-2, L32). The safety sink applies
only a safety stop from an aborted press, never its lines, a confirm or a command: an aborted
press can stop, never confirm or command. `abort_open()` does the same for every open press
when the glasses session drops; `reset()` abandons them with no final (shutdown).
`trigger: text` sessions have no audio and are ignored here (headless `voice.text` goes to the
safety core directly). The ASR runs on one worker thread so the event loop never waits on it.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from edith_common import binframe
from edith_common.clock import ScaledClock
from edith_common.models import VoiceFinal, VoicePartial, VoiceSessionStart, VoiceSessionStop
from pydantic import ValidationError

from edith_companion.safety.confirm_rule import press_aborted

from .asr import SR, AsrEngine, AsrResult, AsrSession
from .snr import SnrMeter

__all__ = ["VoiceService", "SessionResult", "safety_sink"]

log = logging.getLogger("edith.voice")

Emit = Callable[[str, Any], "Awaitable[Any] | Any"]


@dataclass
class SessionResult:
    session_id: str
    trigger: str
    lines: list[str]
    conf: float | None
    engine: str
    profile: str
    model_sha: str | None
    audio_ms: float
    frames: int
    preroll_frames: int
    dropped: int
    gap_filled: int
    end_to_final_ms: float | None     # wall ms from ptt_up/stop receipt to the final (incl. tail)
    finalize_ms: float                # wall ms inside the engine's finish()
    partials_sent: int
    snr_db: float | None = None       # press SNR estimate (L28 gate), None without audio
    aborted: bool = False             # GLS-2/L32: the press was aborted; it may only stop

    @property
    def text(self) -> str:
        return " ".join(s.strip() for s in self.lines if s.strip())


@dataclass
class _Sess:
    sid: str
    trigger: str
    asr: AsrSession | None = None
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    task: asyncio.Task | None = None
    last_seq: int | None = None
    frame_bytes: int = 640
    frames: int = 0
    preroll: int = 0
    dropped: int = 0
    gap_filled: int = 0
    audio_bytes: int = 0
    ending: bool = False
    end_wall: float | None = None
    last_partial_ms: int | None = None
    partials_sent: int = 0
    done: asyncio.Event = field(default_factory=asyncio.Event)
    result: SessionResult | None = None
    snr: SnrMeter = field(default_factory=SnrMeter)
    aborted: bool = False


_END = object()


class _Done:
    def __await__(self):
        return iter(())


class VoiceService:
    def __init__(self, engine: AsrEngine, emit: Emit, *, clock: ScaledClock | None = None,
                 on_final: Callable[[SessionResult], Any] | None = None,
                 partial_min_ms: int = 500, tail_ms: int = 150, max_gap_frames: int = 10,
                 max_session_ms: int = 30_000, orphan_ms: int = 1_000,
                 executor: ThreadPoolExecutor | None = None):
        self.engine = engine
        self._emit_cb = emit
        self.clock = clock or ScaledClock.from_env()
        self.on_final = on_final
        self.partial_min_ms = partial_min_ms
        self.tail_ms = tail_ms
        self.max_gap_frames = max_gap_frames
        self.max_session_ms = max_session_ms
        self.orphan_ms = orphan_ms
        self._own_pool = executor is None
        self._pool = executor or ThreadPoolExecutor(1, thread_name_prefix="edith-asr")
        self._sess: dict[str, _Sess] = {}
        self._open: str | None = None             # the session audio frames go to
        self._orphans: list[tuple[float, dict, bytes]] = []
        self.stats = {"bad_frames": 0, "orphan_dropped": 0, "aborted": 0}
        self._sends: set[asyncio.Task] = set()

    # ------------------------------------------------------------------ helpers
    async def _emit(self, kind: str, body: Any) -> None:
        try:
            r = self._emit_cb(kind, body)
            if inspect.isawaitable(r):
                await r
        except Exception:  # noqa: BLE001 - a broken sink must not kill the ASR loop
            log.exception("voice emit %s failed", kind)

    def _emit_soon(self, kind: str, body: Any) -> None:
        """Downlink send that never blocks the ASR loop or the safety sink (SAF-4)."""
        t = asyncio.get_running_loop().create_task(self._emit(kind, body))
        self._sends.add(t)
        t.add_done_callback(self._sends.discard)

    async def _call(self, fn, *a):
        return await asyncio.get_running_loop().run_in_executor(self._pool, fn, *a)

    @property
    def active(self) -> str | None:
        return self._open

    def result(self, session_id: str) -> SessionResult | None:
        s = self._sess.get(session_id)
        return s.result if s else None

    async def wait_final(self, session_id: str, timeout: float = 10.0) -> SessionResult | None:
        s = self._sess.get(session_id)
        if s is None:
            return None
        await asyncio.wait_for(s.done.wait(), timeout)
        return s.result

    # ------------------------------------------------------------------ inputs
    async def on_session_start(self, msg: VoiceSessionStart | dict) -> None:
        self.start_session(msg)

    def start_session(self, msg: VoiceSessionStart | dict) -> None:
        if isinstance(msg, dict):
            msg = VoiceSessionStart.model_validate(msg)
        if msg.trigger == "text" or msg.session_id in self._sess:
            return
        if self._open is not None:                 # a new press ends the previous one
            self._end(self._open, tail=False)
        s = _Sess(msg.session_id, msg.trigger)
        self._sess[msg.session_id] = s
        self._open = msg.session_id
        s.task = asyncio.get_running_loop().create_task(self._consume(s))
        now = time.monotonic()
        orphans, self._orphans = self._orphans, []
        for t, h, p in orphans:                    # frames that raced ahead of the start
            if now - t <= self.orphan_ms / 1000:
                self._accept(s, h, p)
            else:
                self.stats["orphan_dropped"] += 1

    async def on_audio(self, buf: bytes | bytearray | memoryview) -> None:
        self.audio(buf)

    async def on_audio_frame(self, hdr: dict, payload: bytes) -> None:
        self.audio_frame(hdr, payload)

    def audio(self, buf: bytes | bytearray | memoryview) -> None:
        """One binary WS frame (`[u32 len][JSON header][pcm]`)."""
        try:
            hdr, payload = binframe.unpack(buf)
        except (ValueError, ValidationError):
            self.stats["bad_frames"] += 1
            return
        self.audio_frame(hdr, payload)

    def audio_frame(self, hdr: dict, payload: bytes) -> None:
        if hdr.get("stream") != "audio.up":
            return
        if hdr.get("codec") != "pcm_s16le" or hdr.get("sr", SR) != SR or hdr.get("ch", 1) != 1 \
                or len(payload) % 2:
            self.stats["bad_frames"] += 1
            return
        s = self._sess.get(self._open) if self._open else None
        if s is None:
            self._orphans.append((time.monotonic(), hdr, payload))
            if len(self._orphans) > self.orphan_ms // 20:
                self._orphans.pop(0)
                self.stats["orphan_dropped"] += 1
            return
        self._accept(s, hdr, payload)

    def _accept(self, s: _Sess, hdr: dict, payload: bytes) -> None:
        seq = int(hdr["seq"])
        if s.last_seq is not None and seq <= s.last_seq:
            s.dropped += 1                         # duplicate or late
            return
        if s.audio_bytes / (2 * SR) * 1000 >= self.max_session_ms:
            s.dropped += 1
            return
        if s.last_seq is not None and seq > s.last_seq + 1:
            fill = min(seq - s.last_seq - 1, self.max_gap_frames)
            s.gap_filled += fill
            s.queue.put_nowait(bytes(s.frame_bytes * fill))
            s.audio_bytes += s.frame_bytes * fill
        s.last_seq = seq
        s.frame_bytes = len(payload) or s.frame_bytes
        s.frames += 1
        s.preroll += bool(hdr.get("preroll"))
        s.audio_bytes += len(payload)
        s.snr.add(payload)
        s.queue.put_nowait(payload)

    async def on_press_end(self) -> None:
        self.press_end()

    async def on_session_stop(self, msg: VoiceSessionStop | dict) -> None:
        self.stop_session(msg)

    def press_end(self) -> None:
        """`ptt_up` / `bt_ptt_up` received: the open press ends after the tail."""
        if self._open is not None:
            self._end(self._open, tail=True)

    def stop_session(self, msg: VoiceSessionStop | dict) -> None:
        if isinstance(msg, dict):
            msg = VoiceSessionStop.model_validate(msg)
        s = self._sess.get(msg.session_id)
        if s is None:
            return
        if press_aborted(msg.reason):
            self._abort(s)
            log.info("voice press %s aborted (%s): stop-only final", s.sid, msg.reason)
            return
        self._end(msg.session_id, tail=True)

    def _abort(self, s: _Sess) -> None:
        if not s.aborted and not s.done.is_set():
            s.aborted = True
            self.stats["aborted"] += 1
        self._end(s.sid, tail=False)

    def abort_open(self) -> None:
        """The glasses session dropped: finalize every open press as aborted (L32: it may still
        carry a spoken stop)."""
        self._orphans.clear()
        for s in list(self._sess.values()):
            if not s.done.is_set():
                self._abort(s)

    async def drain(self, timeout: float = 10.0) -> None:
        """Wait for every session's final (or abandonment)."""
        pending = [s.done.wait() for s in self._sess.values() if not s.done.is_set()]
        if pending:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.gather(*pending), timeout)

    def _abandon(self, s: _Sess) -> None:
        if self._open == s.sid:
            self._open = None
        if not s.done.is_set():
            if s.task is not None:
                s.task.cancel()
            if s.asr is not None:
                self._pool.submit(s.asr.close)
            s.done.set()

    def reset(self) -> _Done:
        """Glasses session dropped: abandon every open press without a final. (Awaitable, so
        `await svc.reset()` also works.)"""
        self._open = None
        self._orphans.clear()
        for s in list(self._sess.values()):
            self._abandon(s)
        return _Done()

    async def close(self) -> None:
        self.reset()
        await asyncio.sleep(0)
        if self._own_pool:
            self._pool.shutdown(wait=False)

    # ------------------------------------------------------------------ the session loop
    def _end(self, sid: str, *, tail: bool) -> None:
        s = self._sess.get(sid)
        if s is None or s.ending:
            return
        s.ending = True
        s.end_wall = time.perf_counter()
        if tail and self.tail_ms:
            asyncio.get_running_loop().call_later(
                self.clock.sim_to_wall_s(self.tail_ms / 1000), self._close_input, s)
        else:
            self._close_input(s)

    def _close_input(self, s: _Sess) -> None:
        if self._open == s.sid:
            self._open = None
        s.queue.put_nowait(_END)

    async def _consume(self, s: _Sess) -> None:
        try:
            s.asr = await self._call(self.engine.open_session)
            while True:
                item = await s.queue.get()
                chunks, end = [], item is _END
                if not end:
                    chunks.append(item)
                while not end and not s.queue.empty():   # batch when the ASR is behind
                    nxt = s.queue.get_nowait()
                    if nxt is _END:
                        end = True
                    else:
                        chunks.append(nxt)
                if chunks:
                    part = await self._call(s.asr.feed, b"".join(chunks))
                    if part is not None and not end:
                        await self._partial(s, part)
                if end:
                    break
            res: AsrResult = await self._call(s.asr.finish)
            await self._final(s, res)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("ASR session %s failed", s.sid)
            await self._final(s, AsrResult([], None))

    async def _partial(self, s: _Sess, text: str) -> None:
        now = self.clock.now_ms()
        if s.last_partial_ms is not None and now - s.last_partial_ms < self.partial_min_ms:
            return
        s.last_partial_ms = now
        s.partials_sent += 1
        self._emit_soon("voice.partial", VoicePartial(session_id=s.sid, text=text, conf=None))

    async def _final(self, s: _Sess, res: AsrResult) -> None:
        e2f = (time.perf_counter() - s.end_wall) * 1000 if s.end_wall is not None else None
        s.result = SessionResult(
            s.sid, s.trigger, list(res.lines), res.conf, self.engine.name, self.engine.profile,
            self.engine.model_sha, s.audio_bytes / (2 * SR) * 1000, s.frames, s.preroll,
            s.dropped, s.gap_filled, e2f, res.finalize_ms, s.partials_sent, s.snr.snr_db,
            s.aborted)
        if self._open == s.sid:
            self._open = None
        if self.on_final is not None:              # the safety core first (a STOP, SAF-4)
            try:
                r = self.on_final(s.result)
                if inspect.isawaitable(r):
                    await r
            except Exception:  # noqa: BLE001
                log.exception("on_final failed for %s", s.sid)
        self._emit_soon("voice.final", VoiceFinal(session_id=s.sid, text=s.result.text,
                                                  conf=res.conf))
        log.info("voice final %s lines=%d frames=%d preroll=%d dropped=%d e2f=%.0fms snr=%s%s",
                 s.sid, len(res.lines), s.frames, s.preroll, s.dropped, e2f or -1,
                 None if s.result.snr_db is None else round(s.result.snr_db, 1),
                 " ABORTED" if s.aborted else "")
        s.done.set()


def safety_sink(core, parse_ctx: Callable[[], Any] | Any | None = None,
                on_intent: Callable[[Any], Any] | None = None, *,
                parse: Callable[[SessionResult, Any], Any] | None = None,
                on_dropped: Callable[[SessionResult, Any], Any] | None = None
                ) -> Callable[..., Any]:
    """`on_final` for the D3b `SafetyCore`, the one voice → core path (tests and wiring): every
    ASR line -> `core.on_voice_line` (the confirm rule reads these, with the press SNR estimate
    for the L28 gate), then the D4 parse of the joined text -> `core.on_intent`.

    `sink(res, stop_only=False)`: an aborted press (`res.aborted`, GLS-2/L32) or a press from a
    glasses session that is not the active one (`stop_only`, L33) feeds no lines and applies
    only a `safety_stop`; any other intent goes to `on_dropped`. `parse(res, ctx)` replaces the
    default D4 `interpret` (it may return None)."""
    from edith_companion.intent import interpret

    def sink(res: SessionResult, stop_only: bool = False):
        stop_only = stop_only or res.aborted
        if not stop_only:
            for ln in res.lines:
                core.on_voice_line(res.session_id, ln, res.conf, snr_db=res.snr_db)
        ctx = parse_ctx() if callable(parse_ctx) else parse_ctx
        if parse is not None:
            intent = parse(res, ctx)
        else:
            intent = interpret(res.text, res.profile, ctx, session_id=res.session_id,
                               engine=res.engine, asr_conf=res.conf, model_sha=res.model_sha)
        if intent is None:
            return None
        if on_intent is not None:
            on_intent(intent)
        if stop_only and intent.parsed.kind != "safety_stop":
            if on_dropped is not None:
                on_dropped(res, intent)
            return intent
        core.on_intent(intent)
        return intent

    return sink
