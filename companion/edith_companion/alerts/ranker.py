"""Alert ranking (PLAN §3.5 "Alert ranking", C10, C11, C81): the tier wins outright; within a
tier the additive, explainable score below. Signals are logged on the Alert (`signals`)."""

from __future__ import annotations

from edith_common.models import Alert, AlertSignals

TIER_RANK = {"advisory": 0, "caution": 1, "warning": 2}

W_PROXIMITY = 0.35
W_CLOSING = 0.20
W_RECENCY = 0.15
W_NOVELTY = 0.15
W_CLASS = 0.10
W_CONF = 0.05
AOI_BONUS = 0.10

PREEMPT_MARGIN = 0.2   # a same-tier newcomer must score ≥ current + 0.2 ...
DWELL_MS = 3_000       # ... and the current one must have been shown ≥ 3 s


def score(s: AlertSignals) -> float:
    """`0.35·proximity + 0.20·closing + 0.15·recency + 0.15·novelty + 0.10·class_w + 0.05·conf`,
    +0.1 for an AOI contact (`aoi` > 0)."""
    v = (W_PROXIMITY * s.proximity + W_CLOSING * s.closing + W_RECENCY * s.recency
         + W_NOVELTY * s.novelty + W_CLASS * s.class_w + W_CONF * s.conf)
    if s.aoi > 0:
        v += AOI_BONUS
    return round(v, 6)


def rank_key(a: Alert) -> tuple:
    """Sort key, best first: tier, then score, then oldest, then id (deterministic)."""
    return (-TIER_RANK[a.tier], -a.score, a.created_ms, a.alert_id)


def preempts(new: Alert, current: Alert, shown_ms: int) -> bool:
    """Does `new` replace the displayed `current` after it has been shown for `shown_ms`?"""
    tn, tc = TIER_RANK[new.tier], TIER_RANK[current.tier]
    if tn != tc:
        return tn > tc
    return new.score >= current.score + PREEMPT_MARGIN - 1e-9 and shown_ms >= DWELL_MS
