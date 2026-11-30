"""`WorldView`: the world snapshot the HUD projector reads (WS-H input type, populated by WS-B).

WS-B's `world` module owns the live state; at every HUD tick (on change, ≤10 Hz, plus the 2 Hz
heartbeat) it builds one `WorldView` and calls `HudProjector.project(view, alert_engine.view(now))`.
Everything here is plain data: the projector never mutates it and never reads a clock (the
snapshot's `ts_ms` is "now", ScaledClock epoch ms on the companion).

Field sources (who fills what):

| Field | Source |
|---|---|
| `ts_ms` | `ScaledClock.now_ms()` at snapshot time |
| `operator` | self PLI (GPS / sim) + latest `head.pose` (`heading_deg`, `heading_unc_deg`) |
| `links` | TAK `LinkMonitor` state, GPS source, companion battery, data age, recorder flag |
| `assets` | `AssetState` per drone (assets adapter / MockVehicle telemetry); `task.steps` filled from the proposal when the producer leaves it out |
| `tracks` | perception `Track`s (fused). Dismissed / friend-associated ones may be included; the projector filters them |
| `teammates` | inbound TAK `TeammatePosition`s |
| `points` | scenario named points (NAI 1, checkpoints) |
| `proposal` / `proposal_phase` | safety FSM's live `CommandProposal`; `proposal_phase` is the HUD card state (`sent`, `acked`, `no_ack`, ...) once the FSM has moved past `await_confirm`, else None (derived) |
| `voice` | voice pipeline state, last partial, last heard final |
| `toast` | safety stop toasts (`ALL HOLD`, `D2 HOLD NOT SENT · LINK`) and other companion toasts |
| `feeds` | perception inset encoder: one `FeedView` per drone with a decodable video stream |
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from edith_common.models import AssetState, AssetTask, CommandProposal, TeammatePosition, Track

Tier = Literal["advisory", "caution", "warning"]
VoiceState = Literal["idle", "listening", "processing", "await_confirm", "say_again", "muted",
                     "offline"]
ProposalPhase = Literal["await_confirm", "lockout", "sent", "acked", "no_ack",
                        "not_sent_timeout", "cancelled"]
TASK_OVER = ("rejected", "failed", "aborted", "cancelled")


def task_active(task: AssetTask | None, steps: list[str] | tuple[str, ...] | None = None) -> bool:
    """Is the asset running a confirmed task (4 Hz detection, the HUD inset)? R2-3.

    ``task.status`` is ``"<verb> <status>"`` from ``AssetPorts`` (the runtime) or a bare status
    from ``AssetAdapter.execute``, and a sub-step (``arm``) or an earlier step can report after a
    later one. The task is over once any step is rejected, failed or aborted, or once its last
    step (``steps``, default ``task.steps``) completes; with no steps known, any completion but
    ``arm``'s ends it. A stop's ``hold`` carries no proposal, so it is never a task.
    """
    if task is None or not task.proposal_id:
        return False
    verb, _, status = (task.status or "").rpartition(" ")
    if status in TASK_OVER:
        return False
    if status != "completed":
        return True
    steps = steps or task.steps
    if not steps:
        return verb == "arm"
    last = task.step_idx is None or task.step_idx >= len(steps) - 1
    return not (last and verb in ("", steps[-1]))


@dataclass(frozen=True)
class OperatorView:
    lat: float
    lon: float
    heading_deg: float
    heading_unc_deg: float = 5.0


@dataclass(frozen=True)
class LinksView:
    tak: Literal["ok", "degraded", "lost", "off"] = "ok"
    gps: Literal["ok", "sim", "none"] = "sim"
    companion_battery_pct: float | None = None
    data_age_ms: int = 0
    rec: bool = False


@dataclass(frozen=True)
class PointView:
    """A named point (NAI, checkpoint) drawn as `point` on the mini-map and tape."""
    ref: str
    lat: float
    lon: float
    label: str


@dataclass(frozen=True)
class BoxView:
    alias: str
    cls: Literal["person", "vehicle", "other"]
    bbox_norm: tuple[float, float, float, float]


@dataclass(frozen=True)
class FeedView:
    """A drone video feed the glasses can show in the inset (`video.down/<asset_id>`)."""
    asset_id: str
    frame_age_ms: int
    boxes: tuple[BoxView, ...] = ()

    @property
    def stream(self) -> str:
        return f"video.down/{self.asset_id}"


@dataclass(frozen=True)
class VoiceView:
    state: VoiceState = "idle"
    partial: str | None = None
    last_heard: str | None = None


@dataclass(frozen=True)
class ToastView:
    text: str
    tier: Tier
    until_ms: int
    stop: bool = False  # a safety-stop toast (never hidden by any declutter level)


@dataclass(frozen=True)
class WorldView:
    ts_ms: int
    operator: OperatorView
    links: LinksView = field(default_factory=LinksView)
    assets: tuple[AssetState, ...] = ()
    tracks: tuple[Track, ...] = ()
    teammates: tuple[TeammatePosition, ...] = ()
    points: tuple[PointView, ...] = ()
    proposal: CommandProposal | None = None
    proposal_phase: ProposalPhase | None = None
    voice: VoiceView = field(default_factory=VoiceView)
    toast: ToastView | None = None
    feeds: tuple[FeedView, ...] = ()

    def asset(self, asset_id: str) -> AssetState | None:
        return next((a for a in self.assets if a.asset_id == asset_id), None)

    def track(self, track_id: str) -> Track | None:
        return next((t for t in self.tracks if t.track_id == track_id), None)

    def feed(self, asset_id: str) -> FeedView | None:
        return next((f for f in self.feeds if f.asset_id == asset_id), None)
