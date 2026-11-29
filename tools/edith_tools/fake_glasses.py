"""FakeGlasses: a scripted glasses client over the real WS (sim §5.1 runner seams, C87).

Satisfies `edith_sim.runner.GlassesPort`:

    fg = FakeGlasses(ws_url, token)
    await fg.connect()                    # hello -> companion hello + first hud.state
    fg.on_card_shown(cb)                  # cb(proposal_id), after FakeGlasses emits card_shown
    fg.on_alert_shown(cb)                 # cb(alert_id), after it emits alert_shown
    fg.say("drone one scout nai one")     # ptt_down{held_ms 300, ctx} -> voice.session.start
                                          #   {trigger: text} -> voice.text -> ptt_up
    fg.touch("triple_tap")
    await fg.flush(); await fg.close()

`say`/`touch`/`enqueue` are synchronous (they enqueue in order; safe from the loop thread or
any other thread); a writer task sends them in order. `send_binary` sends a binary frame (audio)
now. Once the companion goes away (`closed`, with the reason in `error`) every send raises
`ConnectionError` and `flush()` raises instead of blocking. Every received `HudState` is recorded in
`states`. `hud.event` follows the hud-core rule (C105, C101): `card_shown` once per proposal
when a state first contains it (re-emitted after reconnect), `card_cleared` on removal;
`alert_cleared` while a card covers the banner and `alert_shown` again when it closes.
Durations are ScaledClock ms; the role is `fake` (allowed with text injection).
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import threading
import time
import uuid
from collections.abc import Callable

import aiohttp
from edith_common import envelope
from edith_common.clock import ScaledClock
from edith_common.models import HudState

__all__ = ["FakeGlasses", "HELLO_FIELDS"]

HELLO_FIELDS = {
    "device": {"model": "fake", "fingerprint": "edith/fake_glasses", "sdk_int": 0},
    "display": {"win_w": 640, "win_h": 480, "eye_w": 640, "eye_h": 480, "eyes": "mono"},
    "input": {"ptt": "hold", "temple_confirm": True},
    "caps": {"inference": [], "camera": False, "tts": False},
}


class FakeGlasses:
    def __init__(self, url: str, token: str = "edith-dev", *, role: str = "fake",
                 src: str = "fake-glasses", clock: ScaledClock | None = None) -> None:
        self.url, self.token, self.role, self.src = url, token, role, src
        self.clock = clock or ScaledClock.from_env()
        self.states: list[HudState] = []
        self.received: list = []          # every inbound Envelope
        self.sent: list = []              # every outbound Envelope, in send order
        self.events: list[tuple[str, str]] = []  # hud.event (kind, ref) emitted
        self.hello = None
        self.t_connect = self.t_hello = self.t_snapshot = None  # monotonic wall s
        self.close_code: int | None = None
        self.closed = False
        self.error: str | None = None
        self._card_cbs: list[Callable[[str], None]] = []
        self._alert_cbs: list[Callable[[str], None]] = []
        self._shown_card: str | None = None
        self._shown_alert: str | None = None
        self._gseq = itertools.count()
        self._q: asyncio.Queue | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: int | None = None
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._tasks: list[asyncio.Task] = []
        self._first_state = asyncio.Event()
        self._new_state = asyncio.Event()

    # ------------------------------------------------------------------ GlassesPort
    def on_card_shown(self, cb: Callable[[str], None]) -> None:
        self._card_cbs.append(cb)

    def on_alert_shown(self, cb: Callable[[str], None]) -> None:
        self._alert_cbs.append(cb)

    def say(self, text: str) -> str:
        """-> the voice session id."""
        sid = f"vs-{uuid.uuid4().hex[:12]}"
        g = next(self._gseq)
        self.enqueue("input.event", {"kind": "ptt_down", "gesture_seq": g, "pointer_count": 1,
                                     "held_ms": 300, "ctx": self.ctx()})
        self.enqueue("voice.session.start", {"session_id": sid, "trigger": "text"})
        self.enqueue("voice.text", {"session_id": sid, "text": text})
        self.enqueue("input.event", {"kind": "ptt_up", "gesture_seq": g, "pointer_count": 1})
        return sid

    def touch(self, kind: str, duration_ms: int | None = None) -> None:
        body: dict = {"kind": kind, "gesture_seq": next(self._gseq),
                      "pointer_count": 2 if kind == "two_finger_hold" else 1}
        if duration_ms is not None:
            body["duration_ms"] = int(duration_ms)
        if kind in ("ptt_down", "bt_ptt_down"):
            body["held_ms"] = 300
        if kind in ("ptt_down", "bt_ptt_down", "two_finger_hold"):
            body["ctx"] = self.ctx()
        self.enqueue("input.event", body)

    # ------------------------------------------------------------------ helpers
    @property
    def last(self) -> HudState | None:
        return self.states[-1] if self.states else None

    def ctx(self) -> dict:
        st = self.last
        c: dict = {}
        if st is not None and st.proposal is not None:
            c["proposal_id"] = st.proposal.proposal_id
        if st is not None and st.alert is not None:
            c["alert_id"] = st.alert.alert_id
        return c

    def sent_kinds(self) -> list[str]:
        return [e.type if e.type != "input.event" else f"input.{e.body.kind}"
                for e in self.sent]

    def enqueue(self, type_: str, body: dict) -> None:
        """Queue one envelope for the writer (in order). Raises `ConnectionError` once closed."""
        if self._loop is None or self._q is None:
            raise ConnectionError("FakeGlasses not connected")
        if self.closed:
            raise ConnectionError(f"companion connection closed ({self.error})")
        env = envelope.make(type_, body, src=self.src, clock=self.clock)
        if threading.get_ident() == self._loop_thread:
            self._q.put_nowait(env)
        else:
            self._loop.call_soon_threadsafe(self._q.put_nowait, env)

    # ------------------------------------------------------------------ connection
    async def connect(self, timeout_s: float = 2.0) -> None:
        self._loop = asyncio.get_running_loop()
        self._loop_thread = threading.get_ident()
        self._q = asyncio.Queue()
        self._session = aiohttp.ClientSession()
        self.t_connect = time.monotonic()
        self._ws = await self._session.ws_connect(self.url, heartbeat=None)
        hello = {"role": self.role, "proto": [1], "token": self.token, **HELLO_FIELDS}
        await self._send_now(envelope.make("sys.hello", hello, src=self.src, clock=self.clock))
        self._shown_card = None  # re-emit card_shown after a reconnect (C105)
        self._first_state.clear()
        self._tasks = [asyncio.create_task(self._reader(), name="fake_glasses.rx"),
                       asyncio.create_task(self._writer(), name="fake_glasses.tx")]
        await asyncio.wait_for(self._first_state.wait(), timeout_s)
        if not self.states:
            raise ConnectionRefusedError(f"companion refused the hello (close {self.close_code})")

    async def _send_now(self, env) -> None:
        assert self._ws is not None
        await self._ws.send_str(env.model_dump_json())
        self.sent.append(env)

    async def send_binary(self, data: bytes) -> None:
        """Send one binary frame (`binframe.pack`) now, after nothing else queued is awaited."""
        if self.closed or self._ws is None:
            raise ConnectionError(f"companion connection closed ({self.error})")
        try:
            await self._ws.send_bytes(data)
        except Exception as e:  # noqa: BLE001 - any transport error means the link is gone
            self._mark_closed(f"send failed: {e!r}")
            raise ConnectionError(self.error) from e

    def _mark_closed(self, why: str) -> None:
        if not self.closed:
            self.closed, self.error = True, why
        q = self._q
        while q is not None and not q.empty():          # unblock flush(): nothing will send
            q.get_nowait()
            q.task_done()
        self._first_state.set()
        self._new_state.set()

    async def _writer(self) -> None:
        assert self._q is not None
        while True:
            env = await self._q.get()
            try:
                if not self.closed:
                    await self._send_now(env)
            except Exception as e:  # noqa: BLE001 - the WS is gone; report, never hang
                self._mark_closed(f"send failed: {e!r}")
            finally:
                self._q.task_done()

    async def flush(self, timeout_s: float = 5.0) -> None:
        """Wait until everything queued is sent. Raises `ConnectionError` if the companion
        connection is (or becomes) closed, `TimeoutError` after `timeout_s`."""
        if self._q is not None and not self.closed:
            await asyncio.wait_for(self._q.join(), timeout_s)
        if self.closed:
            raise ConnectionError(f"companion connection closed ({self.error})")

    async def wait_state(self, pred: Callable[[HudState], bool], timeout_s: float = 5.0,
                         include_existing: bool = False) -> HudState:
        """First HudState matching `pred` received after this call (or any, if
        `include_existing`)."""
        deadline = time.monotonic() + timeout_s
        i = 0 if include_existing else len(self.states)
        while True:
            for st in self.states[i:]:
                if pred(st):
                    return st
            i = len(self.states)
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("no matching hud.state")
            self._new_state.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._new_state.wait(), left)

    async def _reader(self) -> None:
        assert self._ws is not None
        why = "companion closed the WebSocket"
        try:
            async for msg in self._ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                try:
                    env = envelope.parse(msg.data)
                except Exception as e:  # noqa: BLE001 - one bad frame is skipped, not fatal
                    self.error = f"bad frame skipped: {e!r}"
                    continue
                self.received.append(env)
                if env.type == "sys.hello":
                    self.hello = env.body
                    self.t_hello = time.monotonic()
                elif env.type == "sys.ping":
                    t = self.clock.now_ms()
                    self.enqueue("sys.pong", {"t0_ms": env.body.t0_ms, "t1_ms": t, "t2_ms": t})
                elif env.type == "hud.state":
                    self._on_state(env.body)
        except Exception as e:  # noqa: BLE001 - any reader failure closes this client
            why = f"reader failed: {e!r}"
        self.close_code = self._ws.close_code
        self._mark_closed(f"{why} (close code {self.close_code})")  # also unblocks connect()

    def _emit(self, kind: str, ref: str) -> None:
        self.events.append((kind, ref))
        self.enqueue("hud.event", {"kind": kind, "ref": ref, "ts_ms": self.clock.now_ms()})

    def _on_state(self, st: HudState) -> None:
        self.states.append(st)
        if self.t_snapshot is None:
            self.t_snapshot = time.monotonic()
        card = st.proposal.proposal_id if st.proposal is not None else None
        alert = st.alert.alert_id if (st.alert is not None and card is None) else None
        if card != self._shown_card:
            if self._shown_card is not None:
                self._emit("card_cleared", self._shown_card)
            self._shown_card = card
            if card is not None:
                if self._shown_alert is not None:  # the card covers the banner (C101)
                    self._emit("alert_cleared", self._shown_alert)
                    self._shown_alert = None
                self._emit("card_shown", card)
                for cb in list(self._card_cbs):
                    cb(card)
        if alert != self._shown_alert:
            if self._shown_alert is not None:
                self._emit("alert_cleared", self._shown_alert)
            self._shown_alert = alert
            if alert is not None:
                self._emit("alert_shown", alert)
                for cb in list(self._alert_cbs):
                    cb(alert)
        self._first_state.set()
        self._new_state.set()

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self.flush(1.0)
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        if self._ws is not None:
            await self._ws.close()
        if self._session is not None:
            await self._session.close()
