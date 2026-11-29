"""Live terminal demo panel (`./edith up --demo`, `./edith up --demo --script`).

The presenter types what the operator would say; FakeGlasses sends it over the real WebSocket
as a PTT press (`say`), exactly like the headless runner. The panel prints, as they happen:
the read-back card, proposal state changes, voice outcomes, alerts, toasts, safety stops,
drone mode and link changes, plus a status line for every drone.

Commands at the `say>` prompt:
    drone one scout nai one        any utterance (spoken style, as the ASR would produce it)
    confirm / cancel / abort abort
    /tap triple | double | single  temple taps (triple-tap = HOLD ALL)
    /jam drone2 25                 jam drone2's MAVLink + TAK for 25 s
    /status                        print the status block now
    /quit
`--script` plays scenarios/demo_vignette.yaml through the scenario runner with narration.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
from pathlib import Path

__all__ = ["DemoPanel", "NARRATION"]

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
        "tak.link", "safety.invariant_violation", "intent.error"}


def _b(r: dict) -> dict:
    b = r.get("body", r)
    return b if isinstance(b, dict) else r


class DemoPanel:
    def __init__(self, glasses, run_dir: Path, t0_ns: int, out=None) -> None:
        from edith_companion.eventlog import EventTail

        self.g = glasses
        self.tail = EventTail(Path(run_dir) / "events.jsonl")
        self.t0_ms = t0_ns / 1e6
        self.out = out or sys.stdout
        self._last_card: tuple | None = None
        self._last_alert: str | None = None
        self._last_status = ""

    def p(self, s: str = "") -> None:
        print(s, file=self.out, flush=True)

    def narrate(self, text: str) -> None:
        self.p(f"\n  >> {text}")

    def status(self, force: bool = False) -> None:
        st = self.g.last
        if st is None:
            return
        parts = []
        for a in st.assets:
            cd = f" RTL in {a.dll_countdown_s:.0f}s" if a.dll_countdown_s is not None else ""
            parts.append(f"{a.chip} {a.mode_label:<13} link {a.link:<8}{cd}")
        line = " | ".join(parts) + f" | TAK {st.status.tak}"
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
            self.p(f"  [ALERT {a.tier.upper()}] {a.label}{rng} · {a.row2}")
        self._last_alert = aid
        if st.toast:
            pass  # toasts are printed from the event log (once)

    def _event(self, r: dict) -> None:
        k, b = r.get("kind"), _b(r)
        t = (r["t_ms"] - self.t0_ms) / 1000
        if k == "safety.proposal.transition":
            msg = f"proposal {b['asset_id']}: {b.get('from') or '-'} -> {b['to']} ({b.get('reason')})"
        elif k == "safety.voice.outcome":
            msg = f"voice: {b['outcome']} {b.get('detail') or ''}"
        elif k == "safety.safety_stop":
            ns = [n["asset_id"] for n in b.get("not_sent", [])]
            msg = f"SAFETY STOP scope={b['scope']} hold sent to {b['asset_ids']}" + \
                (f", NOT SENT (link lost): {ns}" if ns else "")
        elif k == "safety.toast":
            msg = f"toast: {b['text']}"
        elif k == "asset.link":
            msg = f"{b['asset_id']} link {b.get('prev')} -> {b['state']}"
        elif k == "asset.mode":
            msg = f"{b['asset_id']} mode {b['mode']}{' (armed)' if b.get('armed') else ''}"
        elif k == "alert.created":
            msg = f"alert created: {b.get('alert_kind')} {b.get('tier')}"
        elif k == "tak.link":
            msg = f"TAK link {b['state']}"
        else:
            msg = f"{k}: {str(b)[:120]}"
        self.p(f"  t={t:6.1f}s  {msg}")

    async def run(self) -> None:
        while True:
            for r in self.tail.poll():
                if r.get("kind") in SHOW:
                    self._event(r)
            self._hud()
            self.status()
            await asyncio.sleep(0.2)


async def interactive(sup, panel: DemoPanel) -> None:
    """Read presenter lines from stdin and act on them (runs until /quit or EOF)."""
    loop = asyncio.get_running_loop()
    q: asyncio.Queue[str | None] = asyncio.Queue()

    def on_stdin() -> None:
        line = sys.stdin.readline()
        q.put_nowait(line if line else None)

    try:
        loop.add_reader(sys.stdin.fileno(), on_stdin)
    except (NotImplementedError, ValueError, OSError):
        panel.p("  (stdin not readable; demo runs without input)")
    panel.p(__doc__.split("Commands at the `say>` prompt:")[1].split("`--script`")[0])
    while True:
        print("say> ", end="", flush=True)
        line = await q.get()
        if line is None:
            break
        line = line.strip()
        if not line:
            continue
        if line in ("/quit", "/exit", "quit"):
            break
        if line == "/status":
            panel.status(force=True)
        elif line.startswith("/tap"):
            kind = TAPS.get((line.split() + ["triple"])[1], "triple_tap")
            sup.glasses.touch(kind)
        elif line.startswith("/jam"):
            parts = line.split()
            aid = parts[1] if len(parts) > 1 else "drone2"
            dur = float(parts[2]) if len(parts) > 2 else 25.0
            now = (sup.clock.now_ns() - sup.t0_ns) / 1e9
            sup.jam(now, dur, [f"mavlink:{aid}", "tak:*"])
            panel.p(f"  >> jamming {aid} + TAK for {dur:g} s")
        else:
            sup.glasses.say(line)
    with contextlib.suppress(Exception):
        loop.remove_reader(sys.stdin.fileno())
