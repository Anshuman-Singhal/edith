"""Banner row-2 templates (hud.md §6.1): the only strings producers put in `Alert.row2`.

Each template's worst case is ≤320 px at 20 px on B612-Bold, so with the `+N ◆▲` queue
(≤80 px) row 2 stays ≤400 px (C102). `SAMPLES` lists worst-case instances for width sweeps
(WS-C D4, WS-H D11). Affiliation words follow I6: a machine source is always `UNKNOWN`.
"""

from __future__ import annotations


def age_text(age_s: float) -> str:
    """`12 s` below a minute, then `3 min` (capped at `99 min`)."""
    s = max(0, int(age_s))
    return f"{s} s" if s < 60 else f"{min(99, s // 60)} min"


def contact(source_callsign: str, affiliation_src: str, affiliation: str, age_s: float) -> str:
    """new_contact / contact_close: `DRONE 2 · UNKNOWN · 12 s`."""
    aff = "UNKNOWN" if affiliation_src != "human" else affiliation.upper()
    return f"{source_callsign} · {aff} · {age_text(age_s)}"


def link_lost(state: str, dll_action: str | None = None, countdown_s: float | None = None) -> str:
    """link_lost: `LINK LOST · RTL 0:12`, `LINK LOST · HOLDING`, `LINK DEGRADED`."""
    if state == "degraded":
        return "LINK DEGRADED"
    if countdown_s is not None and dll_action in ("return", "land"):
        c = max(0, int(countdown_s))
        verb = "RTL" if dll_action == "return" else "LAND"
        return f"LINK LOST · {verb} {c // 60}:{c % 60:02d}"
    return "LINK LOST · HOLDING"


def battery_low(pct: float, mode_label: str) -> str:
    """battery_low: `BATT 24% · ORBIT`."""
    return f"BATT {max(0, round(pct))}% · {mode_label[:8]}"


def task_status(status: str, verb: str) -> str:
    """task_status: `ORBIT · ACK`, `SEARCH · COMPLETE`, `SEARCH · FAILED`."""
    return f"{verb.upper()[:8]} · {status.upper()[:10]}"


def tak_link(lost: bool, queued: int = 0) -> str:
    """tak_link: `TAK LOST · QUEUED 12` / `TAK RESTORED`."""
    return f"TAK LOST · QUEUED {min(queued, 9999)}" if lost else "TAK RESTORED"


def geofence(callsign: str) -> str:
    """geofence: `DRONE 1 · OUTSIDE FENCE`."""
    return f"{callsign} · OUTSIDE FENCE"


def teammate_stale(callsign: str, age_s: float) -> str:
    """teammate_stale: `VIKING 1-2 · NO PLI 2 min`."""
    return f"{callsign[:12]} · NO PLI {age_text(age_s)}"


FLOOD_CONTACTS = "MULTIPLE CONTACTS"
FLOOD_ALERTS = "MULTIPLE ALERTS"

SAMPLES: tuple[str, ...] = (
    contact("DRONE 9", "machine", "unknown", 59),
    contact("DRONE 9", "machine", "unknown", 5999),
    contact("DRONE 9", "human", "neutral", 59),
    contact("SENSOR", "human", "hostile", 59),
    link_lost("lost", "return", 599),
    link_lost("lost", "land", 59),
    link_lost("lost"),
    link_lost("degraded"),
    battery_low(100, "SEARCH"),
    task_status("completed", "search"),
    task_status("failed", "observe"),
    tak_link(True, 9999),
    tak_link(False),
    geofence("DRONE 9"),
    teammate_stale("VIKING 1-4", 5999),
    FLOOD_CONTACTS,
    FLOOD_ALERTS,
)
