"""Protocols the safety core depends on (implemented by WS-B's runtime, D3a) and the Draft type
the resolver (WS-C D4) hands to the gate."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from edith_common.models import (
    Alert,
    AssetState,
    Execution,
    Readback,
    ResolvedTarget,
    Step,
    TeammatePosition,
    Track,
)

__all__ = ["Clock", "AssetPort", "WorldView", "Draft", "Emit", "Resolver"]

Emit = Callable[[str, Any], None]


class Clock(Protocol):
    def now_ms(self) -> int: ...


@runtime_checkable
class AssetPort(Protocol):
    """What the core may ask of an asset. Every method is non-blocking: it hands the message(s)
    to the outbound classifier and returns an `Execution` (normally `status="sent"`). Later
    lifecycle (`accepted`, `in_progress`, `completed`, ...) comes back via
    `SafetyCore.on_execution`. Motion methods carry `proposal_id` so the outbound classifier can
    ask `SafetyCore.authorize_motion(asset_id, proposal_id)` before each MAVLink send (I1, I7).
    There is no generic `send_command` and no weapons/payload/countermeasure method."""

    def cancel_tasks(self, asset_id: str) -> list[str]:
        """Cancel adapter-side repeating tasks, retries and pending uploads (follow re-issue,
        command retries). Returns the cancelled task ids. Called BEFORE `hold` (I7, L16)."""
        ...

    def begin_task(self, asset_id: str, proposal_id: str, steps: list[str]) -> None:
        """Optional: a confirmed proposal's step verbs, before its first action, so the asset's
        `AssetState.task.steps` is known without reading the proposal (task_active)."""
        ...

    def hold(self, asset_id: str, *, stop_id: str) -> Execution: ...       # SAFE (AUTO.LOITER)
    def arm(self, asset_id: str, *, proposal_id: str, step_idx: int) -> Execution: ...
    def takeoff(self, asset_id: str, alt_agl_m: float, *, proposal_id: str,
                step_idx: int) -> Execution: ...
    def goto(self, asset_id: str, lat: float, lon: float, alt_agl_m: float, *,
             proposal_id: str, step_idx: int) -> Execution: ...
    def orbit(self, asset_id: str, lat: float, lon: float, radius_m: float, alt_agl_m: float,
              *, proposal_id: str, step_idx: int, verb: str = "orbit") -> Execution: ...
    def upload_mission(self, asset_id: str, area: list[tuple[float, float]], alt_agl_m: float,
                       *, takeoff: bool, proposal_id: str, step_idx: int) -> Execution: ...
    def start_mission(self, asset_id: str, *, proposal_id: str, step_idx: int) -> Execution: ...
    def follow(self, asset_id: str, uid: str, standoff_m: float, *, proposal_id: str,
               step_idx: int) -> Execution: ...
    def rtl(self, asset_id: str, *, proposal_id: str, step_idx: int) -> Execution: ...
    def land(self, asset_id: str, *, proposal_id: str, step_idx: int) -> Execution: ...


class WorldView(Protocol):
    """Read-only world snapshot (WS-B `world`). `safety.testing.SimpleWorld` implements it."""

    def asset(self, asset_id: str) -> AssetState | None: ...
    def asset_ids(self) -> list[str]: ...
    def home(self, asset_id: str) -> tuple[float, float] | None: ...
    def track(self, track_id: str) -> Track | None: ...
    def teammate(self, uid: str) -> TeammatePosition | None: ...
    def alert(self, alert_id: str) -> Alert | None: ...
    def asset_for_ref(self, asset_ref: str) -> str | None:
        """Map a parsed callsign (`"1"`, `"D1"`, `"drone1"`, an asset_id) to an asset_id."""
        ...


@dataclass
class Draft:
    """Resolver output for one command (D4 builds it; the gate checks it)."""

    asset_id: str
    steps: list[Step]
    resolved_target: ResolvedTarget
    readback: Readback
    area: list[tuple[float, float]] | None = None   # search polygon (lat, lon)
    track_id: str | None = None                      # observe contact: frozen at confirm (C51)
    follow_uid: str | None = None                    # follow: friendly uid only (C51)
    extra: dict[str, Any] = field(default_factory=dict)


# Resolver: CommandIntent -> Draft, or a str reason (SAY_AGAIN / REJECTED text).
Resolver = Callable[[Any], "Draft | str"]
