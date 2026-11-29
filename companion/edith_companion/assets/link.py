"""MAVLink link monitor (interfaces §6, C89). Pure; time is injected (ScaledClock seconds).

Liveness counts **any** inbound message. `degraded` after `degraded_after_s` (1.5 s) of
silence, `lost` at the profile's `COM_DL_LOSS_T`. While not `ok`,
`dll_countdown_s = COM_DL_LOSS_T + COM_FAIL_ACT_T − silence` (clamped at 0): the time until the
vehicle takes `NAV_DLL_ACT` after its `COM_FAIL_ACT_T` hold.
"""

from __future__ import annotations

from dataclasses import dataclass

from edith_companion.assets.px4 import dll_countdown_s

__all__ = ["LinkMonitor", "OK", "DEGRADED", "LOST"]

OK, DEGRADED, LOST = "ok", "degraded", "lost"


@dataclass
class LinkMonitor:
    dl_loss_t: float = 20.0
    fail_act_t: float = 5.0
    degraded_after_s: float = 1.5
    last_heard_s: float | None = None
    _state: str = LOST  # nothing heard yet

    def on_message(self, t_s: float) -> None:
        self.last_heard_s = t_s if self.last_heard_s is None else max(self.last_heard_s, t_s)

    def silence_s(self, t_s: float) -> float:
        return float("inf") if self.last_heard_s is None else max(0.0, t_s - self.last_heard_s)

    def state(self, t_s: float) -> str:
        s = self.silence_s(t_s)
        if s >= self.dl_loss_t:
            return LOST
        if s >= self.degraded_after_s:
            return DEGRADED
        return OK

    def update(self, t_s: float) -> tuple[str, str] | None:
        """-> (prev, new) when the state changed since the last call."""
        new = self.state(t_s)
        if new != self._state:
            prev, self._state = self._state, new
            return prev, new
        return None

    def dll_countdown_s(self, t_s: float) -> float | None:
        if self.last_heard_s is None or self.state(t_s) == OK:
            return None
        return max(0.0, dll_countdown_s(self.silence_s(t_s), self.dl_loss_t, self.fail_act_t))

    def next_transition_s(self, t_s: float) -> float:
        """Sim seconds until the state would next change if silence continues."""
        s = self.silence_s(t_s)
        for edge in (self.degraded_after_s, self.dl_loss_t):
            if s < edge:
                return edge - s
        return 1.0
