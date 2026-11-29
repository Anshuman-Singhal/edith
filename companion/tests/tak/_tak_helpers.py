"""Shared test doubles for the TAK tests."""

from __future__ import annotations

from edith_common.geo import SCENARIO_ORIGIN, enu_to_lla
from edith_common.models import Track

T0 = 1_795_000_000_000


class ManualClock:
    """Duck-typed ScaledClock whose time only moves when told."""

    speed = 1.0

    def __init__(self, t_ms: int = T0):
        self.t = t_ms

    def now_ms(self) -> int:
        return self.t

    def now_ns(self) -> int:
        return self.t * 1_000_000

    def advance(self, s: float) -> None:
        self.t += int(s * 1000)

    async def asleep(self, s: float) -> None:  # pragma: no cover
        self.advance(s)


def make_track(track_id="7", cls="person", e=100.0, n=200.0, status="confirmed", t_ms=T0,
               **kw) -> Track:
    lat, lon, _ = enu_to_lla(e, n, 0.0, SCENARIO_ORIGIN)
    d = dict(track_id=track_id, alias=f"contact {track_id}", cls=cls, conf=0.8, hits=4, window=5,
             geo={"lat": lat, "lon": lon, "ce_m": 8.0}, vel={"e_mps": 0.0, "n_mps": 0.0},
             geo_quality="metric", first_seen_ms=t_ms - 2000, last_seen_ms=t_ms,
             source_assets=["drone1"], status=status, novelty=0.5, affiliation="unknown",
             affiliation_src="machine", cot_uid=f"EDITH-companion-01-trk-{track_id}",
             det_ids=["d1"])
    d.update(kw)
    return Track(**d)
