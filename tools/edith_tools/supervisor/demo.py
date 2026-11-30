"""Live terminal demo panel (`./edith up --demo [--mic] [--wav F]`, `--demo --script`,
`--demo --glasses`, `--demo --emulator`). Presenter guide: docs/walkthroughs/companion-and-demo.md.

The presenter types what the operator would say; FakeGlasses sends it over the real WebSocket
as a PTT press (`say`), exactly like the headless runner. With `--mic` the laptop microphone
is a PTT press over the same WebSocket (binary `audio.up` → the companion's VoiceService →
Moonshine); `--wav` injects a WAV the same way. With `--glasses` the real glasses are the
operator's HUD and microphone; typed commands go to the companion over loopback HTTP only
(`/ui/say`). `--emulator` is the same path with the desktop HUD emulator as the glasses (no
mic: confirm with its two-finger hold, H, or /touch). The panel prints, as they happen: the read-back card, proposal state changes,
what the ASR heard (with the press SNR), voice outcomes, alerts, toasts, safety stops, drone
mode and link changes, plus a status line for every drone.

Commands at the `say>` prompt:
    drone one scout nai one        any utterance (spoken style, as the ASR would produce it)
    confirm / cancel / abort abort
    (Enter) or /ptt                --mic: start talking; Enter again stops the press
    /wav clip.wav                  inject a WAV as one PTT press
    /touch                         companion touch-confirm the open card (1.2 s hold)
    /tap triple | double | single  temple taps (triple-tap = HOLD ALL)
    /stop                          HOLD ALL (same as /tap triple)
    /jam drone2 25                 jam drone2's MAVLink + TAK for 25 s
    /status                        print the status block now
    /help                          this list
    /quit                          (or Ctrl-C, Ctrl-D)
With --glasses a typed "confirm" is refused: confirm on the glasses, or /touch.
/stop and /status answer at once, even during a /touch hold.
`--script` plays scenarios/demo_vignette.yaml through the scenario runner with narration.
Typed lines, /touch and /wav run one after another in the order typed; /status, /stop, /tap,
/jam and /help do not wait for them. In a terminal the panel prints above the `say>` line and
redraws what was being typed.
"""

from __future__ import annotations

import asyncio
import codecs
import collections
import contextlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from edith_common.io import JsonlTail
from edith_common.io import body as _b

from edith_tools.cli.util import adb_path, lan_ips

__all__ = ["DemoPanel", "NARRATION", "AudioPresser", "PanelGlasses", "LineReader", "lan_ip",
           "glasses_banner", "mic_backend", "mic_install_hint", "setup_mic", "interactive",
           "MIC_INSTALL", "CONFIRM_HINT", "NO_GLASSES"]

MIC_INSTALL = ("uv sync --all-extras   (sounddevice is in the voice extra; Linux also needs "
               "PortAudio: sudo apt install libportaudio2)")
PORTAUDIO_INSTALL = ("PortAudio is missing: sudo apt install libportaudio2   "
                     "(macOS: brew install portaudio)")
CONFIRM_HINT = "typed confirm is refused with --glasses: confirm on the glasses, or /touch"
NO_GLASSES = ("no glasses connected — the card can't be confirmed (re-run the provisioning "
              "line from the box, or Ctrl-C and ./edith up --demo)")

NARRATION = {
    "scout": "Operator, by voice: send Drone 1 to scout NAI 1. Drone 1 is on the ground, so the "
             "companion composes LAUNCH + SEARCH under one read-back.",
    "scout_ok": "The card is on the glasses; after the 600 ms lockout the operator says CONFIRM. "
                "Only now may motion messages leave the companion.",
    "ovw": "Drone 2: overwatch my position, radius 150 m.",
    "ovw_ok": "Confirmed. Drone 2 launches and orbits the operator.",
    "orb2": "A command the operator never confirms: it expires and nothing is sent.",
    "dism": "A planted false positive (a deer seen as a person): the operator says DISMISS.",
    "watch": "A vehicle appears on Drone 1's search leg. The operator says WATCH...",
    "mark": "...then MARK: it goes to the team's TAK picture as a human-marked contact.",
    "jam": "Jamming: Drone 2's link and the TAK mesh drop for 25 s. Drone 2 holds, then "
           "returns home on its own (PX4 data-link-loss failsafe).",
    "atk": "Out-of-scope request ('attack'): rejected, nothing sent. No weapons, ever.",
    "stop": "Triple-tap on the temple: HOLD ALL. Immediate, no confirmation needed.",
}

TAPS = {"triple": "triple_tap", "double": "double_tap", "single": "tap", "tap": "tap"}
SHOW = {"safety.proposal.transition", "safety.voice.outcome", "safety.safety_stop",
        "safety.toast", "safety.confirm.rejected", "asset.link", "asset.mode", "alert.created",
        "tak.link", "safety.invariant_violation", "intent.error", "voice.final",
        "voice.unavailable", "session.open", "session.closed", "gateway.refused"}
GLASSES_ROLES = ("glasses", "emulator", "fake")
_EXC_LINE = re.compile(r"^[A-Za-z_][\w.]*(Error|Exception)\b.*")
_NO_ACK = re.compile(r"no COMMAND(_ACK for \d+|…)")
# The core has one expiry reason, worded for the PTT grace case; say what the presenter saw (N1)
EXPIRED = {"ptt_up not received in time": "not confirmed in time"}


def asr_failure(log: Path, session_id: str | None) -> str | None:
    """Why the companion's ASR failed this voice session: the exception line of the traceback
    the VoiceService logs as `ASR session <id> failed` (None if it did not fail)."""
    try:
        lines = log.read_text(errors="replace").splitlines()
    except OSError:
        return None
    mark = f"ASR session {session_id} failed"
    at = next((i for i in range(len(lines) - 1, -1, -1) if mark in lines[i]), None)
    if at is None:
        return None
    return next((ln for ln in lines[at + 1:] if _EXC_LINE.match(ln)), lines[at])


class DemoPanel:
    def __init__(self, glasses, run_dir: Path, t0_ns: int, out=None) -> None:
        self.g = glasses
        self.tail = JsonlTail(Path(run_dir) / "events.jsonl")
        self.log = Path(run_dir) / "logs" / "companion.log"
        self.t0_ms = t0_ns / 1e6
        self.out = out or sys.stdout
        self._last_card: tuple | None = None
        self._last_alert: str | None = None
        self._last_status = ""
        self.glasses_sessions: dict[str, str] = {}        # session id -> role
        self.asr = "-"                                     # -, ok, off, FAILED
        self.companion = "up"                              # up, NOT ANSWERING, DOWN
        self.line: LineReader | None = None                # set while interactive() reads

    @property
    def glasses_connected(self) -> bool:
        return bool(self.glasses_sessions)

    def p(self, s: str = "") -> None:
        if self.line is not None:
            self.line.write(s)              # above the presenter's typing (F2)
        else:
            print(s, file=self.out, flush=True)

    def narrate(self, text: str) -> None:
        self.p(f"\n  >> {text}")

    def down(self, why: str) -> None:
        """The companion (or a child process) is gone: say so loudly, once."""
        if self.companion != "DOWN":
            self.companion = "DOWN"
            self.p(f"\n  !! COMPANION DOWN: {why}\n  !! the demo is stopping; start it again "
                   "with ./edith up (the log tail follows)")

    def status(self, force: bool = False) -> None:
        answering = getattr(self.g, "answering", True)
        if self.companion != "DOWN":
            was, self.companion = self.companion, "up" if answering else "NOT ANSWERING"
            if was != self.companion and not answering:
                self.p("  !! COMPANION NOT ANSWERING (panel polls of /ui/hud fail)")
        st = self.g.last
        if st is None or not (st.assets or force):     # nothing to say before the drones (N2)
            if force and st is None:
                self.p("  [status] waiting for the companion's first HUD state")
            return
        parts = []
        for a in st.assets:
            cd = f" RTL in {a.dll_countdown_s:.0f}s" if a.dll_countdown_s is not None else ""
            parts.append(f"{a.chip} {a.mode_label:<13} link {a.link:<8}{cd}")
        roles = set(self.glasses_sessions.values())
        glasses = "connected" if "glasses" in roles else "emulator" if "emulator" in roles \
            else "simulated" if roles else "none"
        line = " | ".join([*parts, f"TAK {st.status.tak}", f"glasses: {glasses}",
                           f"asr {self.asr}"])
        if self.companion != "up":
            line += f" | COMPANION {self.companion}"
        if force or line != self._last_status:
            self._last_status = line
            self.p(f"  [status] {line}")

    def _hud(self) -> None:
        st = self.g.last
        if st is None:
            return
        card = (st.proposal.proposal_id, tuple(st.proposal.rows), st.proposal.state) \
            if st.proposal else None
        if card and (self._last_card is None or card[:2] != self._last_card[:2]):
            self.p("  +------------------------------------------------+")
            for r in card[1]:
                self.p(f"  | {r:<46} |")
            self.p("  +------- say CONFIRM (or cancel) ----------------+")
        self._last_card = card
        aid = st.alert.alert_id if st.alert else None
        if aid and aid != self._last_alert:
            a = st.alert
            rng = f" ~{a.range_m:.0f} m" if a.range_m is not None else ""
            row2 = _NO_ACK.sub("no ACK (link?)", a.row2 or "")       # N8: no raw MAV_CMD ids
            self.p(f"  [ALERT {a.tier.upper()}] {a.label}{rng} · {row2}")
        self._last_alert = aid
        if st.toast:
            pass  # toasts are printed from the event log (once)

    def _event(self, r: dict) -> None:
        k, b = r.get("kind"), _b(r)
        t = (r["t_ms"] - self.t0_ms) / 1000
        if k == "safety.proposal.transition":
            why = b.get("reason")
            why = EXPIRED.get(why, why) if b.get("to") == "expired" else why
            msg = f"proposal {b['asset_id']}: {b.get('from') or '-'} -> {b['to']} ({why})"
        elif k == "safety.voice.outcome":
            msg = f"voice: {b['outcome']} {b.get('detail') or ''}"
        elif k == "safety.safety_stop":
            ns = [n["asset_id"] for n in b.get("not_sent", [])]
            msg = f"SAFETY STOP scope={b['scope']} hold sent to {b['asset_ids']}" + \
                (f", NOT SENT (link lost): {ns}" if ns else "")
        elif k == "safety.toast":
            msg = f"toast: {_NO_ACK.sub('no ACK (link?)', b['text'])}"
        elif k == "asset.link":
            msg = f"{b['asset_id']} link {b.get('prev')} -> {b['state']}"
        elif k == "asset.mode":
            msg = f"{b['asset_id']} mode {b['mode']}{' (armed)' if b.get('armed') else ''}"
        elif k == "alert.created":
            msg = f"alert created: {b.get('alert_kind')} {b.get('tier')}"
        elif k == "tak.link":
            msg = f"TAK link {b['state']}"
        elif k == "voice.final":
            snr = b.get("snr_db")
            eng = b.get("engine") or "?"
            how = eng + (f", press SNR {snr:.0f} dB" if snr is not None else "")
            msg = f"heard: {b.get('text')!r} ({how})"
            if not eng.startswith("text"):
                why = None if (b.get("text") or "").strip() else \
                    asr_failure(self.log, b.get("session_id"))
                self.asr = "FAILED" if why else "ok"
                if why:   # an audio press came back empty and the companion logged why
                    msg += f"\n            !! ASR FAILED on the companion: {why}" \
                           "\n            !! (Moonshine did not load? ./edith doctor --demo; " \
                           "typed lines and /touch still work)"
        elif k == "voice.unavailable":
            self.asr = "off"
            msg = f"no ASR on the companion: {b.get('reason') or 'run ./edith fetch voice'}"
        elif k == "session.open":
            if b.get("role") in GLASSES_ROLES:
                self.glasses_sessions[b.get("session_id")] = b["role"]
            msg = f"GLASSES CONNECTED ({b.get('role')}, session {b.get('session_id')})"
        elif k == "session.closed":
            self.glasses_sessions.pop(b.get("session_id"), None)
            msg = f"GLASSES DISCONNECTED ({b.get('role')}, session {b.get('session_id')})"
        elif k == "gateway.refused":
            msg = (f"glasses connection REFUSED ({b.get('code')}): {b.get('reason')} "
                   "(wrong token? re-run the provisioning line from the box)")
        elif k == "safety.confirm.rejected":
            msg = f"confirm refused (rule {b.get('rule')}): {b.get('reason')}"
        else:
            msg = f"{k}: {str(b)[:120]}"
        self.p(f"  t={t:6.1f}s  {msg}" if t >= 0 else f"  t= setup   {msg}")   # N2

    async def run(self) -> None:
        while True:
            try:
                # what was heard prints before what it caused (N3)
                recs = sorted((r for r in self.tail.poll() if r.get("kind") in SHOW),
                              key=lambda r: r.get("kind") != "voice.final")
                for r in recs:
                    self._event(r)
                self._hud()
                self.status()
            except Exception as e:  # noqa: BLE001 - one odd record never stops the panel
                self.p(f"  (panel: skipped a record: {e!r})")
            await asyncio.sleep(0.2)


# ---------------------------------------------------------------------------- audio presses
def mic_backend():
    """`(sounddevice, None)` when the laptop mic is usable, else `(None, why)`."""
    try:
        import sounddevice as sd  # type: ignore[import-not-found]
        sd.query_devices(kind="input")
    except (ImportError, OSError, Exception) as e:  # noqa: BLE001 - PortAudio/no device
        return None, f"{type(e).__name__}: {e}"
    return sd, None


def mic_install_hint(why: str | None) -> str:
    return PORTAUDIO_INSTALL if why and "PortAudio library not found" in why else \
        f"Install it with: {MIC_INSTALL}"


def setup_mic(presser, panel) -> bool:
    """Open the laptop mic for `presser`; on any failure print why and fall back to typing."""
    sd, why = mic_backend()
    if sd is not None:
        try:
            presser.open_mic(sd)
            return True
        except Exception as e:  # noqa: BLE001 - PortAudio rejects the rate/device (RUN-15)
            presser.close()
            why = f"{type(e).__name__}: {e}"
    panel.p(f"edith up: --mic: no microphone ({why}).\n  {mic_install_hint(why)}\n"
            "  Falling back to typed input.")
    return False


class AudioPresser:
    """PTT presses carrying audio over FakeGlasses' WebSocket, framed like the glasses
    (interfaces §3): `ptt_down{held_ms, ctx}` → `voice.session.start{trigger: ptt}` → binary
    `audio.up` 20 ms pcm_s16le frames (the 300 ms before the press as `preroll`, C46) →
    150 ms tail → `ptt_up` → `voice.session.stop`."""

    SR, FRAME, PREROLL, TAIL_S = 16_000, 320, 15, 0.15

    def __init__(self, glasses, out=None) -> None:
        self.g = glasses
        self.out = out or sys.stdout
        self._aseq = 0
        self._ring: collections.deque = collections.deque(maxlen=self.PREROLL)
        self._q: asyncio.Queue | None = None
        self._stream = None
        self._sid: str | None = None
        self._sender: asyncio.Task | None = None
        self._gseq = 900_000
        self.loop: asyncio.AbstractEventLoop | None = None

    @property
    def talking(self) -> bool:
        return self._sid is not None

    @property
    def has_mic(self) -> bool:
        return self._stream is not None

    def _frame(self, pcm16: bytes, pre: bool) -> bytes:
        from edith_common import binframe

        self._aseq += 1
        return binframe.pack({"stream": "audio.up", "seq": self._aseq,
                              "ts_ms": self.g.clock.now_ms(), "codec": "pcm_s16le",
                              "sr": self.SR, "ch": 1, "preroll": pre}, pcm16)

    async def _begin(self) -> str:
        self._gseq += 1
        sid = f"vs-{uuid.uuid4().hex[:12]}"
        self.g.enqueue("input.event", {"kind": "ptt_down", "gesture_seq": self._gseq,
                                       "pointer_count": 1, "held_ms": 300, "ctx": self.g.ctx()})
        self.g.enqueue("voice.session.start", {"session_id": sid, "trigger": "ptt"})
        await self.g.flush()
        return sid

    async def _end(self, sid: str) -> None:
        self.g.enqueue("input.event", {"kind": "ptt_up", "gesture_seq": self._gseq,
                                       "pointer_count": 1})
        self.g.enqueue("voice.session.stop", {"session_id": sid, "trigger": "ptt"})
        await self.g.flush()

    async def press_pcm(self, x) -> str:
        """One press carrying float32 16 kHz audio, paced at real time."""
        from edith_companion.voice.asr import float_to_pcm16

        raw = float_to_pcm16(x)
        fb = self.FRAME * 2
        frames = [raw[i:i + fb].ljust(fb, b"\0") for i in range(0, len(raw), fb)]
        sid = await self._begin()
        t_next = time.perf_counter()
        for i, fr in enumerate(frames):
            pre = i < self.PREROLL
            await self.g.send_binary(self._frame(fr, pre))
            if not pre:
                t_next += 0.02
                if (d := t_next - time.perf_counter()) > 0:
                    await asyncio.sleep(d)
        await self._end(sid)
        return sid

    async def press_wav(self, path: str | Path) -> str:
        from edith_companion.voice.synth import pad, read_wav

        return await self.press_pcm(pad(read_wav(path), 0, 150))

    # ---- live mic
    def open_mic(self, sd) -> None:
        import numpy as np

        self.loop = asyncio.get_running_loop()
        self._q = asyncio.Queue()

        def cb(indata, frames, t, status):  # noqa: ARG001 - sounddevice signature
            pcm = (np.clip(indata[:, 0], -1.0, 32767 / 32768) * 32768).astype("<i2").tobytes()
            self.loop.call_soon_threadsafe(self._push, pcm)

        stream = sd.InputStream(samplerate=self.SR, channels=1, dtype="float32",
                                blocksize=self.FRAME, callback=cb)
        stream.start()
        self._stream = stream

    def _push(self, pcm: bytes) -> None:
        if self._sid is None:
            self._ring.append(pcm)
        elif self._q is not None:
            self._q.put_nowait(pcm)

    async def start_talking(self) -> None:
        if self._sid is not None or self._q is None:
            return
        sid = await self._begin()
        pre, self._ring = list(self._ring), collections.deque(maxlen=self.PREROLL)
        for fr in pre:
            await self.g.send_binary(self._frame(fr, True))
        self._sid = sid

        async def pump():
            while True:
                fr = await self._q.get()
                if fr is None:
                    return
                with contextlib.suppress(ConnectionError):   # reported by stop_talking
                    await self.g.send_binary(self._frame(fr, False))

        self._sender = asyncio.create_task(pump())

    async def stop_talking(self) -> None:
        sid = self._sid
        if sid is None:
            return
        await asyncio.sleep(self.TAIL_S)               # the glasses' 150 ms tail
        self._sid = None
        self._q.put_nowait(None)
        if self._sender is not None:
            await self._sender
        self._q = asyncio.Queue()
        await self._end(sid)

    def close(self) -> None:
        if self._stream is not None:
            with contextlib.suppress(Exception):
                self._stream.stop()
                self._stream.close()
            self._stream = None


# ---------------------------------------------------------------------------- real glasses
def lan_ip() -> str:
    """This laptop's address on the LAN (best guess; `--glasses <ip>` overrides it)."""
    return lan_ips()[0]


EMULATOR_BANNER = "\n".join([
    "  +--------------------------- HUD EMULATOR ---------------------------+",
    "  | the desktop emulator is the glasses (the only glasses session)",
    "  | type commands at say>; confirm on the emulator (hold H) or /touch",
    "  | typed confirm is refused; closing the emulator window ends the demo",
    "  +-------------------------------------------------------------------+"])


def glasses_banner(ips: list[str] | str, ws_port: int, token: str,
                   adb: tuple[str | None, bool] | None = None) -> str:
    """The REAL GLASSES box: every LAN address (best first, N12), then the provisioning lines
    with this run's IP, port and token (F4). `adb` = `adb_path()` (path, on PATH?)."""
    ips = [ips] if isinstance(ips, str) else list(ips)
    ip, url = ips[0], f"ws://{ips[0]}:{ws_port}/v1/ws"
    adb_exe, on_path = adb if adb is not None else adb_path()
    lines = [
        "  +--------------------------- REAL GLASSES ---------------------------+",
        f"  | laptop LAN IP  {ip}",
        *([f"  |   other addresses: {', '.join(ips[1:])}  (wrong one? restart with "
           "--glasses <ip>)"] if len(ips) > 1 else []),
        f"  | WS port        {ws_port}      token  {token}",
        "  | provision the glasses (USB) -- docs/bringup/INSTALL.md §7:",
        f"  |   tools/bringup.sh --hud --peer-ip {ip} --port {ws_port} --token {token}",
        "  | or by hand:",
        f"  |   {'adb' if on_path or adb_exe is None else adb_exe} shell am start -n "
        f"edith.glasses/edith.app.HudActivity --es ws {url} --es token {token}"]
    if adb_exe is None:
        lines.append("  |   (adb not found: sdkmanager 'platform-tools', or use bringup.sh)")
    elif not on_path:
        lines.append(f"  |   (adb is not on PATH; found {adb_exe})")
    return "\n".join([
        *lines,
        "  | the HUD shows COMPANION LOST if it cannot reach the laptop (same Wi-Fi?)",
        "  | confirm on the glasses (voice or temple); typed confirm is refused; /touch works",
        "  +--------------------------------------------------------------------+"])


def _ui_request(base: str, path: str, token: str, body: dict | None = None,
                timeout: float = 5.0) -> dict:
    """One `/ui/*` call (L30): `Authorization: Bearer <token>`, JSON in and out."""
    url = base + path
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="GET" if body is None else "POST",
                                 headers={"Authorization": f"Bearer {token}",
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _http_error(e: urllib.error.HTTPError) -> dict:
    try:
        return json.loads(e.read() or b"{}")
    except ValueError:
        return {}


class PanelGlasses:
    """The panel's side of `--demo --glasses`: no WebSocket session (the real glasses own it).
    Typed text → `POST /ui/say`, HOLD ALL → `POST /ui/stop`, HUD mirror ← `GET /ui/hud` at
    5 Hz; all loopback with `Authorization: Bearer <token>`. Quacks like FakeGlasses for
    DemoPanel / ScenarioRunner. `answering` goes False after 3 failed polls in a row."""

    closed = False
    error = None

    def __init__(self, http_port: int, token: str, clock) -> None:
        self.base = f"http://127.0.0.1:{http_port}"
        self.token, self.clock = token, clock
        self.states: list = []
        self.events: list = []
        self.failures = 0
        self._task: asyncio.Task | None = None

    @property
    def answering(self) -> bool:
        return self.failures < 3

    def on_card_shown(self, cb) -> None:
        pass

    def on_alert_shown(self, cb) -> None:
        pass

    @property
    def last(self):
        return self.states[-1] if self.states else None

    def ctx(self) -> dict:
        return {}

    def say(self, text: str) -> str:
        """-> the companion's voice session id. Raises `ValueError(CONFIRM_HINT)` when the
        companion refuses a typed confirm (HTTP 409, L29)."""
        try:
            return _ui_request(self.base, "/ui/say", self.token, {"text": text}).get(
                "result") or ""
        except urllib.error.HTTPError as e:
            if e.code == 409 and _http_error(e).get("error") == "typed_confirm_refused":
                raise ValueError(CONFIRM_HINT) from None
            raise

    def stop_all(self) -> None:
        _ui_request(self.base, "/ui/stop", self.token, {})

    def touch(self, kind: str, duration_ms: int | None = None) -> str | None:
        """HOLD ALL for a triple tap; other taps only come from the temple (-> a note)."""
        if kind == "triple_tap":
            self.stop_all()
            return None
        return f"  ({kind} comes from the glasses temple in --glasses mode)"

    def fetch(self):
        from edith_common.models import HudState

        return HudState.model_validate(_ui_request(self.base, "/ui/hud", self.token,
                                                   timeout=2))

    async def connect(self, timeout_s: float = 5.0) -> None:
        loop = asyncio.get_running_loop()
        self.states.append(await loop.run_in_executor(None, self.fetch))

        async def poll():
            while True:
                await asyncio.sleep(0.2)
                try:
                    st = await loop.run_in_executor(None, self.fetch)
                except Exception:  # noqa: BLE001 - counted; the panel says NOT ANSWERING
                    self.failures += 1
                    continue
                self.failures = 0
                self.states = self.states[-50:] + [st]

        self._task = asyncio.create_task(poll())

    async def flush(self, timeout_s: float = 5.0) -> None:
        pass

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()


def touch_confirm(sup, hold_ms: int = 1200, glasses_connected: bool = True) -> str:
    """Companion touch confirm of the open card (C33, SAF-10): `POST /ui/touch/down`, hold, then
    `POST /ui/touch/up`. The companion stamps both ends and replies with the core's verdict;
    a refusal with no glasses connected says so (the card never reached them, F3)."""
    st = sup.glasses.last
    if st is None or st.proposal is None:
        return "no card open" + ("" if glasses_connected else f": {NO_GLASSES}")
    from edith_common.ports import port

    base = f"http://127.0.0.1:{port('http', 0, sup.base)}"
    body = {"proposal_id": st.proposal.proposal_id}
    try:
        _ui_request(base, "/ui/touch/down", sup.args.token, body)
        time.sleep(hold_ms / 1000)  # runs in an executor thread, not on the event loop
        r = _ui_request(base, "/ui/touch/up", sup.args.token, body)
    except urllib.error.HTTPError as e:
        return f"touch refused (HTTP {e.code}: {_http_error(e).get('error')})"
    if r.get("ok"):
        return "touch confirm accepted"
    if not glasses_connected:
        return f"touch refused: {NO_GLASSES}"
    return f"touch refused ({r.get('reason') or 'no reason given'})"


def is_typed_confirm(line: str) -> bool:
    """A typed line the panel must not send in --glasses mode (L29): any 'confirm' token."""
    from edith_companion.safety.confirm_rule import normalize

    return "confirm" in normalize(line).split()


USAGE = __doc__.split("Commands at the `say>` prompt:")[1].split("`--script`")[0]


async def _jam(sup, panel: DemoPanel, parts: list[str]) -> None:
    aids = list(sup.assets())
    aid = parts[1] if len(parts) > 1 else aids[-1]
    try:
        dur = float(parts[2]) if len(parts) > 2 else 25.0
    except ValueError:
        dur = -1.0
    if aid not in aids or not 0 < dur <= 600 or len(parts) > 3:
        panel.p(f"  usage: /jam <{'|'.join(aids)}> [seconds 1..600]   e.g. /jam {aids[-1]} 25")
        return
    now = (sup.clock.now_ns() - sup.t0_ns) / 1e9
    sup.jam(now, dur, [f"mavlink:{aid}", "tak:*"])
    panel.p(f"  >> jamming {aid} + TAK for {dur:g} s")


async def _command(sup, panel: DemoPanel, line: str, presser) -> bool:
    """Act on one presenter line. Returns False to quit."""
    loop = asyncio.get_running_loop()
    parts = line.split()
    cmd = parts[0].lower() if parts else ""
    glasses = isinstance(sup.glasses, PanelGlasses)
    if cmd in ("/quit", "/exit", "quit", "exit"):
        return False
    if cmd in ("/help", "/?", "help"):
        panel.p(USAGE)
    elif cmd == "/wav":
        if presser is None:
            panel.p("  /wav is not available with --glasses (the operator talks into the "
                    "glasses)")
        elif len(parts) < 2:
            panel.p("  usage: /wav <file.wav>")
        else:
            path = line.split(maxsplit=1)[1]
            await presser.press_wav(path)
            panel.p(f"  >> WAV press sent: {path}")
    elif cmd == "/touch":
        connected = panel.glasses_connected or not glasses
        panel.p("  >> " + await loop.run_in_executor(None, touch_confirm, sup, 1200, connected))
    elif cmd == "/status":
        panel.status(force=True)
    elif cmd in ("/tap", "/stop"):
        kind = "triple" if cmd == "/stop" else (parts[1].lower() if len(parts) > 1
                                                else "triple")
        if kind not in TAPS or len(parts) > 2:
            panel.p("  usage: /tap triple | double | single   (triple = HOLD ALL)")
        elif glasses:
            if note := await loop.run_in_executor(None, sup.glasses.touch, TAPS[kind]):
                panel.p(note)
        else:
            sup.glasses.touch(TAPS[kind])
    elif cmd == "/jam":
        await _jam(sup, panel, parts)
    elif cmd.startswith("/"):
        panel.p(f"  unknown command {cmd!r}." + USAGE)
    elif glasses and is_typed_confirm(line):
        panel.p(f"  {CONFIRM_HINT}")
    elif glasses:
        if not panel.glasses_connected:
            panel.p(f"  {NO_GLASSES}")
        await loop.run_in_executor(None, sup.glasses.say, line)
    else:
        sup.glasses.say(line)
    return True


def _is_serial(line: str) -> bool:
    """Lines that wait their turn (typed utterances, /touch, /wav); the rest answer at once."""
    cmd = line.split()[0].lower() if line.split() else ""
    return cmd in ("/touch", "/wav") or not (cmd.startswith("/") or cmd in (
        "quit", "exit", "help"))


def _failed(panel: DemoPanel, e: Exception) -> None:
    panel.p(f"  command failed: {e}" if isinstance(e, ValueError)
            else f"  command failed: {type(e).__name__}: {e}")


async def interactive(sup, panel: DemoPanel, stdin=None) -> None:
    """Read presenter lines from stdin and act on them (runs until /quit or EOF). A bad line
    prints why and the prompt comes back: nothing typed ends the demo but /quit (RUN-4).
    Typed lines, /touch and /wav run in order on one worker task, so /status and /stop never
    wait behind a 1.2 s touch hold or a slow /ui/say."""
    loop = asyncio.get_running_loop()
    rd = LineReader(stdin or sys.stdin, panel.out)
    if not rd.start(loop):
        panel.p("  (stdin not readable; demo runs without input)")
    panel.line = rd
    panel.p(USAGE)
    presser: AudioPresser | None = getattr(sup, "presser", None)
    mic = presser is not None and presser.has_mic
    if mic:
        panel.p("  MIC: press Enter (or type /ptt) to start talking, Enter again to stop.")
    serial: asyncio.Queue[str] = asyncio.Queue()

    async def in_order() -> None:
        while True:
            line = await serial.get()
            try:
                await _command(sup, panel, line, presser)
            except Exception as e:  # noqa: BLE001 - report, keep the demo alive
                _failed(panel, e)
            finally:
                serial.task_done()

    worker = asyncio.create_task(in_order())
    try:
        while True:
            rd.set_prompt("[talking] Enter to stop > " if presser and presser.talking
                          else "say> ")
            line = await rd.q.get()
            if line is None:
                break
            line = line.strip()
            try:
                if presser is not None and presser.talking:
                    await presser.stop_talking()
                    panel.p("  (press ended; waiting for the ASR final)")
                    if not line or line == "/ptt":
                        continue
                if not line or line == "/ptt":
                    if mic:
                        await presser.start_talking()
                    elif line == "/ptt":
                        panel.p("  mic unavailable (see above); typed lines still work"
                                if getattr(getattr(sup, "args", None), "mic", False) else
                                "  no mic: run with --mic (needs `" + MIC_INSTALL + "`)")
                    continue
                if _is_serial(line):
                    serial.put_nowait(line)
                    continue
                await asyncio.sleep(0)            # a line queued just before starts first
                if not await _command(sup, panel, line, presser):
                    break
            except Exception as e:  # noqa: BLE001 - report, keep the demo alive
                _failed(panel, e)
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(serial.join(), 15)   # /quit after a pasted script
        if presser is not None and presser.talking:
            with contextlib.suppress(Exception):
                await presser.stop_talking()
    finally:
        worker.cancel()
        panel.line = None
        rd.close()


class LineReader:
    """Presenter input (F2, F7, R2-6). `os.read` takes every byte that has arrived, decodes it as
    UTF-8 with replacement and queues each complete line at once, so two lines in one read or a
    paste never strand a line in a buffer, and bad bytes are a line, not a traceback.

    On a terminal (stdin and stdout both TTYs) it owns the input line, readline-style: cbreak
    mode (Ctrl-C still interrupts), its own echo, Backspace / Ctrl-U / Ctrl-W, Ctrl-D on an
    empty line = EOF, arrow keys ignored; `write()` clears the input line, prints the panel
    line and redraws the prompt with what was typed so far. Otherwise output is plain lines and
    the prompt is printed as before."""

    def __init__(self, stdin, out, tty: bool | None = None) -> None:
        self.out = out
        try:
            self.fd: int | None = stdin.fileno()
        except (AttributeError, OSError, ValueError):
            self.fd = None
        if tty is None:
            tty = self.fd is not None and os.isatty(self.fd) and \
                bool(getattr(out, "isatty", lambda: False)())
        self.tty = tty
        self.q: asyncio.Queue[str | None] = asyncio.Queue()
        self.prompt, self.buf = "", ""
        self._shown = False                  # the prompt line is on screen
        self._dec = codecs.getincrementaldecoder("utf-8")("replace")
        self._partial = ""
        self._esc = 0                         # 1 after ESC, 2 inside a CSI/SS3 sequence
        self._cr = False
        self._saved = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def start(self, loop: asyncio.AbstractEventLoop) -> bool:
        if self.fd is None:
            return False
        try:
            loop.add_reader(self.fd, self._on_readable)
        except (NotImplementedError, ValueError, OSError):
            return False
        self._loop = loop
        if self.tty:
            import termios
            import tty

            try:
                self._saved = termios.tcgetattr(self.fd)
                tty.setcbreak(self.fd)
            except termios.error:
                self.tty = False
        return True

    def close(self) -> None:
        if self._loop is not None:
            with contextlib.suppress(Exception):
                self._loop.remove_reader(self.fd)
            self._loop = None
        if self._saved is not None:
            import termios

            with contextlib.suppress(termios.error, OSError):
                termios.tcsetattr(self.fd, termios.TCSADRAIN, self._saved)
            self._saved = None
        if self.tty and self._shown:
            self._raw("\r\x1b[2K")
            self._shown = False

    # ---- output
    def _raw(self, s: str) -> None:
        self.out.write(s)
        self.out.flush()

    def write(self, s: str) -> None:
        if not self.tty:
            print(s, file=self.out, flush=True)
            return
        self._raw("\r\x1b[2K" + s + "\n" + (self.prompt + self.buf if self._shown else ""))

    def set_prompt(self, prompt: str) -> None:
        self.prompt = prompt
        if self.tty:
            self._shown = True
            self._redraw()
        else:
            print(prompt, end="", file=self.out, flush=True)

    def _redraw(self) -> None:
        self._raw("\r\x1b[2K" + self.prompt + self.buf)

    # ---- input
    def _on_readable(self) -> None:
        try:
            data = os.read(self.fd, 4096)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b""
        if not data:                          # EOF: the last unterminated line still counts
            if self._loop is not None:
                with contextlib.suppress(Exception):
                    self._loop.remove_reader(self.fd)
            tail = self._partial + self._dec.decode(b"", final=True)
            if tail.strip() and not self.tty:
                self.q.put_nowait(tail)
            self.q.put_nowait(None)
            return
        text = self._dec.decode(data)
        if self.tty:
            self._keys(text)
            return
        self._partial += text
        *lines, self._partial = self._partial.split("\n")
        for ln in lines:
            self.q.put_nowait(ln.rstrip("\r"))

    def _keys(self, text: str) -> None:
        for ch in text:
            cr, self._cr = self._cr, False
            if self._esc == 1:
                self._esc = 2 if ch in "[O" else 0
            elif self._esc == 2:
                if "@" <= ch <= "~":
                    self._esc = 0
            elif ch == "\x1b":
                self._esc = 1
            elif ch in "\r\n":
                if ch == "\n" and cr:
                    continue                  # CR LF (a paste): one line
                self._cr = ch == "\r"
                line, self.buf, self._shown = self.buf, "", False
                self._raw("\n")
                self.q.put_nowait(line)
            elif ch == "\x04":
                if not self.buf:
                    self.q.put_nowait(None)
            elif ch in "\x7f\x08":
                self.buf = self.buf[:-1]
                self._redraw()
            elif ch == "\x15":
                self.buf = ""
                self._redraw()
            elif ch == "\x17":
                head = self.buf.rstrip()
                self.buf = head[:head.rfind(" ") + 1]
                self._redraw()
            elif ch == "\t" or ch >= " ":
                ch = " " if ch == "\t" else ch
                self.buf += ch
                self._raw(ch)
