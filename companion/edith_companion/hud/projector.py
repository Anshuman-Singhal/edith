"""`HudProjector`: `WorldView` + `AlertView` → `HudState` v2 (PLAN §3.7, hud.md, interfaces §4).

    proj = HudProjector()
    proj.settings.night = True                       # voice hud_cmd "night mode"
    state = proj.project(world_view, engine.view(now))   # HudState model (validated)
    body = proj.project_dict(world_view, engine.view(now))  # wire body for `hud.state`

Rules (each is a D3c test):
- **I6.** Every machine-sourced track is drawn `unknown` (entity kind and caret style) whatever
  its `affiliation` field says; only `affiliation_src=human` can yield `hostile` (red) or
  `friend`. Friend-associated tracks (`assoc_friend_uid`) are not drawn: the friend's own PLI
  symbol stands for them (C52). Dismissed and tentative (`new`) tracks are not drawn (a single
  low-confidence hit is not a contact). Row 2 of a track alert says
  `UNKNOWN` for machine tracks.
- **Mini-map.** Relative ENU metres (north-up; the glasses rotate heading-up). Entities outside
  `map_range_m` are left off the map (they keep their tape caret). ≤12 symbols; beyond that the
  lowest-priority ones are clustered. Stale after 30 s, `last known Nm` label after 120 s,
  removed at 5 min.
- **Inset policy.** An inset appears only for: the WATCH-pinned alert's feed, the displayed
  alert's feed, an explicit `show D<n>` request, or a tasked drone's feed — and only if that
  drone has a feed. Night mode: on request only, auto-closed 10 s after the request. `hide feed`
  closes it.
- **Declutter** `full|min|warn`. `min` drops unmarked unknowns, points, clusters and ADVISORY
  banners; `warn` keeps only self, own drones and a WARNING's subject, and only a WARNING banner.
  No level hides the card, a toast (stop toasts included), the voice state or a WARNING.
- **Text.** Rows 2/3 and card rows are fitted by measured width on B612-Bold (hud.md §3:
  row 2 ≤400 px, row 3 and card rows ≤490 px at 20 px; inset label ≤170 px at 16 px).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from edith_common import geo, schema
from edith_common.models import (
    AssetState,
    HudAlert,
    HudAlertQueue,
    HudAsset,
    HudBox,
    HudCaret,
    HudCluster,
    HudEntity,
    HudInset,
    HudMinimap,
    HudOperator,
    HudProposal,
    HudState,
    HudStatus,
    HudTape,
    HudToast,
    HudUndo,
    HudVoice,
    Track,
)

from ..alerts import row2 as row2_t
from ..alerts.engine import AlertView
from . import textfit as tf
from .world_view import FeedView, WorldView, task_active

MAP_RANGES_M = (250, 500, 1000, 2000)
MAX_SYMBOLS = 12
STALE_MS = 30_000
LAST_KNOWN_MS = 120_000
REMOVE_MS = 300_000
FRAME_FROZEN_MS = 1_000
NIGHT_INSET_MS = 10_000
BEARINGLESS = {"link_lost", "battery_low", "task_status", "tak_link"}
_MODE_LABEL = {"AUTO.LOITER": "HOLD", "POSCTL.ORBIT": "ORBIT", "AUTO.MISSION": "SEARCH",
               "AUTO.RTL": "RTL", "AUTO.LAND": "LAND", "AUTO.TAKEOFF": "TKOFF"}
_CARET_STYLE = {"friend": "friend", "own_drone": "own_drone", "unknown": "unknown",
                "hostile": "warning", "point": "point"}
_PRIORITY = {"self": 0, "alert": 1, "own_drone": 2, "hostile": 3, "friend": 4, "marked": 5,
             "unknown": 6, "point": 7}
_VISIBLE_TIERS = {"full": {"advisory", "caution", "warning"}, "min": {"caution", "warning"},
                  "warn": {"warning"}}


@dataclass
class HudSettings:
    """Operator HUD settings, changed by voice `hud_cmd`s (voice.md §1)."""
    night: bool = False
    declutter: Literal["full", "min", "warn"] = "full"
    quiet: bool = False
    map_range_m: int = 500
    show_asset: str | None = None      # "show D2" -> asset_id
    show_since_ms: int = 0
    hide_feed: bool = False
    cruise_mps: float = 10.0           # vehicle profile MPC_XY_CRUISE (sim/profiles/quad_sim.yaml)

    def show(self, asset_id: str, now_ms: int) -> None:
        self.show_asset, self.show_since_ms, self.hide_feed = asset_id, now_ms, False

    def hide(self) -> None:
        self.show_asset, self.hide_feed = None, True

    def set_map_range(self, range_m: int) -> None:
        if range_m not in MAP_RANGES_M:
            raise ValueError(f"map range must be one of {MAP_RANGES_M}")
        self.map_range_m = range_m

    def apply_cmd(self, verb: str, params: dict) -> bool:
        """A voice `hud_cmd` (voice.md §1). Only `map` changes a setting here; returns whether it
        applied. The older `map_<m>` verb form is still accepted."""
        if verb.startswith("map_") and verb[4:].isdigit():
            verb, params = "map", {"range_m": int(verb[4:])}
        if verb == "map":
            self.set_map_range(int(params["range_m"]))
            return True
        return False


def track_kind(t: Track) -> Literal["unknown", "hostile", "friend"]:
    """I6: a machine source is only ever `unknown`; only a human reclassifies."""
    if t.affiliation_src != "human":
        return "unknown"
    if t.affiliation == "hostile":
        return "hostile"
    if t.affiliation == "friend":
        return "friend"
    return "unknown"


def _r1(x: float) -> float:
    return round(float(x), 1)


def _brg(x: float) -> float:
    return geo.wrap360(round(geo.wrap360(x), 1)) % 360.0


@dataclass
class _Cand:
    ref: str
    kind: str
    prio: int
    e: float
    n: float
    dist: float
    bearing: float
    marked: bool = False
    heading: float | None = None
    label: str | None = None
    age_ms: int = 0
    stale: bool = False


class HudProjector:
    def __init__(self, settings: HudSettings | None = None, validate: bool = True) -> None:
        self.settings = settings or HudSettings()
        self.validate = validate
        self._seq = 0

    # ------------------------------------------------------------------ public
    def project(self, w: WorldView, av: AlertView | None = None) -> HudState:
        av = av or AlertView()
        s = self.settings
        now = w.ts_ms
        op = w.operator
        alert = av.current if av.current and av.current.tier in _VISIBLE_TIERS[s.declutter] \
            else None
        alert_ref = alert.ref.track_id if alert else None
        warning_ref = alert_ref if alert and alert.tier == "warning" else None

        cands = self._candidates(w, alert_ref, warning_ref)
        entities, clusters = self._minimap(cands)
        carets = [HudCaret(ref=c.ref, bearing_deg=c.bearing, style=_CARET_STYLE[c.kind])
                  for c in cands if c.kind != "self"]

        proposal = self.card(self._proposal(w), w, av)
        voice_state = w.voice.state
        if proposal is not None and proposal.state in ("await_confirm", "lockout") \
                and voice_state == "idle":
            voice_state = "await_confirm"

        self._seq += 1
        hs = HudState(
            seq=self._seq, ts_ms=now, mode="night" if s.night else "day",
            declutter=s.declutter, quiet=s.quiet,
            operator=HudOperator(lat=op.lat, lon=op.lon, heading_deg=_brg(op.heading_deg),
                                 heading_unc_deg=_r1(max(0.0, op.heading_unc_deg))),
            status=HudStatus(tak=w.links.tak, gps=w.links.gps,
                             companion_battery_pct=w.links.companion_battery_pct,
                             data_age_ms=max(0, int(w.links.data_age_ms)), rec=w.links.rec),
            assets=[self._chip(a, now) for a in sorted(w.assets, key=lambda a: a.chip)],
            minimap=HudMinimap(range_m=float(s.map_range_m), entities=entities,
                               clusters=clusters),
            tape=HudTape(carets=carets),
            alert=self._alert(w, av, alert),
            proposal=proposal,
            toast=self._toast(w, av),
            undo=HudUndo(alert_id=av.undo[0], until_in_ms=max(0, av.undo[1] - now))
            if av.undo else None,
            inset=self._inset(w, av, alert),
            voice=HudVoice(state=voice_state, partial=w.voice.partial,
                           last_heard=w.voice.last_heard),
        )
        if self.validate:
            schema.validate("HudState", hs.model_dump(mode="json"))
        return hs

    def project_dict(self, w: WorldView, av: AlertView | None = None) -> dict[str, Any]:
        return self.project(w, av).model_dump(mode="json")

    # ------------------------------------------------------------------ pieces
    def _candidates(self, w: WorldView, alert_ref: str | None,
                    warning_ref: str | None) -> list[_Cand]:
        now, op, dc = w.ts_ms, w.operator, self.settings.declutter
        org = geo.Origin(lat=op.lat, lon=op.lon)

        def place(ref, kind, prio_key, lat, lon, **kw) -> _Cand:
            e, n, _ = geo.lla_to_enu(lat, lon, 0.0, org)
            dist = (e * e + n * n) ** 0.5
            b = _brg(geo.bearing_deg(op.lat, op.lon, lat, lon)) if dist > 0.05 else 0.0
            return _Cand(ref=ref, kind=kind, prio=_PRIORITY[prio_key], e=_r1(e), n=_r1(n),
                         dist=dist, bearing=b, **kw)

        out = [_Cand(ref="self", kind="self", prio=0, e=0.0, n=0.0, dist=0.0, bearing=0.0,
                     heading=_brg(op.heading_deg))]
        for a in w.assets:
            age = max(0, now - a.link.last_heard_ms)
            out.append(place(a.asset_id, "own_drone", "own_drone", a.pos.lat, a.pos.lon,
                             heading=_brg(a.att.yaw_deg), label=a.chip, age_ms=age,
                             stale=a.link.state == "lost"))
        for tm in w.teammates:
            age = max(0, now - tm.ts_ms)
            if age >= REMOVE_MS:
                continue
            label = tm.callsign.split()[-1]
            if age >= LAST_KNOWN_MS:
                label = f"{label} · last known {age // 60_000}m"
            out.append(place(tm.uid, "friend", "friend", tm.pos.lat, tm.pos.lon,
                             heading=_brg(tm.course_deg), label=label, age_ms=age,
                             stale=age >= STALE_MS))
        for t in w.tracks:
            age = max(0, now - t.last_seen_ms)
            if (t.status in ("new", "dismissed") or t.assoc_friend_uid is not None
                    or age >= REMOVE_MS):
                continue
            kind = track_kind(t)
            marked = t.status == "marked"
            label = {"person": "P", "vehicle": "V"}.get(t.cls, "?")
            if age >= LAST_KNOWN_MS:
                label = f"{label} · last known {age // 60_000}m"
            key = "alert" if t.track_id == alert_ref else (
                "marked" if marked and kind == "unknown" else kind)
            out.append(place(t.track_id, kind, key, t.geo.lat, t.geo.lon, marked=marked,
                             label=label, age_ms=age, stale=age >= STALE_MS))
        for p in w.points:
            out.append(place(p.ref, "point", "point", p.lat, p.lon, label=p.label))

        def keep(c: _Cand) -> bool:
            if dc == "full":
                return True
            if dc == "min":
                return c.kind in ("self", "own_drone", "friend", "hostile") or c.marked \
                    or c.ref == alert_ref
            return c.kind in ("self", "own_drone") or c.ref == warning_ref

        out = [c for c in out if keep(c)]
        out.sort(key=lambda c: (c.prio, round(c.dist, 1), c.ref))
        return out

    def _minimap(self, cands: list[_Cand]) -> tuple[list[HudEntity], list[HudCluster]]:
        rng = float(self.settings.map_range_m)
        inside = [c for c in cands if c.kind == "self" or c.dist <= rng]
        if len(inside) <= MAX_SYMBOLS or self.settings.declutter != "full":
            keep, rest = inside[:MAX_SYMBOLS], []
        else:   # 11 symbols + clusters of the (≥2) lowest-priority rest
            keep, rest = inside[:MAX_SYMBOLS - 1], inside[MAX_SYMBOLS - 1:]
        clusters: list[HudCluster] = []
        if rest:
            cell = rng / 4.0
            groups: dict[tuple[int, int], list[_Cand]] = {}
            for c in rest:
                groups.setdefault((int(c.e // cell), int(c.n // cell)), []).append(c)
            multi = [g for g in groups.values() if len(g) >= 2]
            singles = [c for g in groups.values() if len(g) == 1 for c in g]
            if not multi:
                multi, singles = [singles], []
            for c in singles:   # fold singletons into the nearest multi-cluster
                best = min(multi, key=lambda g: (sum(x.e for x in g) / len(g) - c.e) ** 2
                           + (sum(x.n for x in g) / len(g) - c.n) ** 2)
                best.append(c)
            for g in sorted(multi, key=lambda g: min(x.ref for x in g)):
                clusters.append(HudCluster(rel_e_m=_r1(sum(x.e for x in g) / len(g)),
                                           rel_n_m=_r1(sum(x.n for x in g) / len(g)),
                                           count=len(g)))
        ents = [HudEntity(ref=c.ref, kind=c.kind, marked=c.marked, rel_e_m=c.e, rel_n_m=c.n,
                          heading_deg=c.heading, label=c.label, age_ms=c.age_ms, stale=c.stale)
                for c in keep]
        return ents, clusters

    @staticmethod
    def _chip(a: AssetState, now: int) -> HudAsset:
        mode = "STBY" if a.landed and not a.armed else _MODE_LABEL.get(a.mode,
                                                                       a.mode.split(".")[-1])
        task = ""
        if a.task.steps:
            idx = a.task.step_idx if a.task.step_idx is not None else len(a.task.steps) - 1
            task = a.task.steps[min(idx, len(a.task.steps) - 1)].upper()
        return HudAsset(asset_id=a.asset_id, chip=a.chip, mode_label=mode,
                        battery_pct=_r1(a.battery_pct), link=a.link.state, task_label=task,
                        dll_countdown_s=_r1(a.failsafe.dll_countdown_s)
                        if a.failsafe.dll_countdown_s is not None else None)

    def _alert(self, w: WorldView, av: AlertView, a) -> HudAlert | None:
        if a is None:
            return None
        now, op = w.ts_ms, w.operator
        track = w.track(a.ref.track_id) if a.ref.track_id and not av.is_flood else None
        bearing, rng, ce = a.bearing_deg, a.range_m, a.ce_m
        row2 = a.row2
        if track is not None:
            bearing = _brg(geo.bearing_deg(op.lat, op.lon, track.geo.lat, track.geo.lon))
            rng = geo.range_m(op.lat, op.lon, track.geo.lat, track.geo.lon)
            ce = track.geo.ce_m
            src = w.asset(track.source_assets[0]) if track.source_assets else None
            who = src.callsign if src else "SENSOR"
            row2 = row2_t.contact(who, track.affiliation_src, track.affiliation,
                                  (now - track.first_seen_ms) / 1000)
        if a.kind in BEARINGLESS or av.is_flood:
            bearing = rng = ce = None
        actions = " · ".join(x.upper().replace("_", " ") for x in a.actions)
        row3 = f"say {actions}" if actions else ""
        shown = av.shown_since_ms if av.shown_since_ms is not None else now
        q = av.queue
        return HudAlert(
            alert_id=a.alert_id, tier=a.tier, label=a.label,
            bearing_deg=bearing if bearing is None else _brg(bearing),
            range_m=None if rng is None else _r1(rng), ce_m=None if ce is None else _r1(ce),
            row2=tf.fit(row2, tf.ROW2_PX, tf.ROW2_MAX),
            row3=tf.fit(row3, tf.ROW3_PX, tf.ROW3_MAX),
            gesture_dismiss=bool(a.gesture_dismiss and a.tier != "warning"),
            shown_since_ms=shown,
            flash_until_ms=av.flash_until_ms if av.flash_until_ms is not None else shown,
            queue=HudAlertQueue(count=sum(q.values()), warning=q["warning"],
                                caution=q["caution"], advisory=q["advisory"]))

    @staticmethod
    def _proposal(w: WorldView) -> HudProposal | None:
        p = w.proposal
        if p is None or p.state in ("superseded", "invalidated"):
            return None
        now = w.ts_ms
        lockout_in = max(0, p.lockout_until_ms - now)
        phase = w.proposal_phase
        if phase is None:
            phase = {"confirmed": "sent", "dispatched": "sent", "cancelled": "cancelled",
                     "expired": "not_sent_timeout"}.get(
                p.state, "lockout" if lockout_in > 0 or p.card_shown_ms is None
                else "await_confirm")
        return HudProposal(
            proposal_id=p.proposal_id,
            rows=[tf.fit(r, tf.CARD_PX, tf.CARD_MAX) for r in p.readback.rows],
            expires_in_ms=max(0, p.expires_ms - now), lockout_in_ms=lockout_in,
            confirm_with=list(p.confirm_with), state=phase)

    def card(self, hp: HudProposal | None, w: WorldView, av: AlertView) -> HudProposal | None:
        """What the card shows beyond the safety FSM's block (`HudBridge` calls this on
        `SafetyCore.hud_proposal()` too): `queue`, every alert waiting behind the card, the
        covered banner alert included (the card covers the banner, hud.md §6), in the tiers the
        declutter level shows, or None; and `eta_s` once SENT."""
        if hp is None:
            return None
        shown = _VISIBLE_TIERS[self.settings.declutter]
        q = {t: n if t in shown else 0 for t, n in av.queue.items()}
        if av.current is not None and av.current.tier in shown:
            q[av.current.tier] += 1
        n = sum(q.values())
        return hp.model_copy(update={"queue": HudAlertQueue(count=n, **q) if n else None,
                                     "eta_s": self._eta_s(w) if hp.state == "sent" else None})

    def _eta_s(self, w: WorldView) -> int | None:
        """Straight-line time from the asset to the proposal's target at the profile cruise
        speed (an estimate: no climb, no corners)."""
        p = w.proposal
        a = w.asset(p.asset_id) if p is not None else None
        if a is None:
            return None
        t = p.resolved_target
        return round(geo.range_m(a.pos.lat, a.pos.lon, t.lat, t.lon) / self.settings.cruise_mps)

    @staticmethod
    def _toast(w: WorldView, av: AlertView) -> HudToast | None:
        now = w.ts_ms
        if w.toast is not None and w.toast.until_ms > now:   # stop toasts win
            return HudToast(text=w.toast.text, tier=w.toast.tier,
                            until_in_ms=w.toast.until_ms - now)
        if av.toast is not None and av.toast[1] > now:
            return HudToast(text=av.toast[0], tier="advisory", until_in_ms=av.toast[1] - now)
        return None

    def _inset(self, w: WorldView, av: AlertView, alert) -> HudInset | None:
        s, now = self.settings, w.ts_ms
        if s.hide_feed:
            return None

        def track_feed(track_id: str | None) -> FeedView | None:
            t = w.track(track_id) if track_id else None
            if t is None:
                return None
            for aid in t.source_assets:
                f = w.feed(aid)
                if f is not None:
                    return f
            return None

        pick: tuple[FeedView, bool, str | None] | None = None
        alert_feed = track_feed(alert.ref.track_id) if alert is not None \
            and not av.is_flood else None
        if s.night:
            if s.show_asset and now - s.show_since_ms < NIGHT_INSET_MS and w.feed(s.show_asset):
                pick = (w.feed(s.show_asset), True, None)
        elif s.declutter == "warn":
            if alert is not None and alert.tier == "warning" and alert_feed is not None:
                pick = (alert_feed, False, alert.alert_id)
        else:
            pinned_feed = track_feed(av.pinned.ref.track_id) if av.pinned else None
            tasked = [a for a in sorted(w.assets, key=lambda a: a.chip)
                      if task_active(a.task) and w.feed(a.asset_id)]
            if pinned_feed is not None:
                pick = (pinned_feed, True, None)
            elif alert_feed is not None:
                pick = (alert_feed, False, alert.alert_id)
            elif s.show_asset and w.feed(s.show_asset):
                pick = (w.feed(s.show_asset), True, None)
            elif tasked:
                pick = (w.feed(tasked[0].asset_id), False, None)
        if pick is None:
            return None
        feed, pinned, crop_alert = pick
        a = w.asset(feed.asset_id)
        chip = a.chip if a else feed.asset_id
        age = max(0, int(feed.frame_age_ms))
        label = (f"{chip} · FROZEN {age // 1000}s" if age > FRAME_FROZEN_MS
                 else f"{chip} · LIVE · {age / 1000:.1f}s")
        hidden = {t.alias for t in w.tracks
                  if t.status == "dismissed" or t.assoc_friend_uid is not None}
        boxes = [HudBox(alias=b.alias, cls=b.cls, bbox_norm=list(b.bbox_norm))
                 for b in feed.boxes if b.alias not in hidden]
        return HudInset(stream=feed.stream,
                        label=tf.fit(label, tf.INSET_LABEL_PX, tf.INSET_LABEL_MAX),
                        frame_age_ms=age, pinned=pinned, boxes=boxes,
                        crop_stream=f"video.crop/{crop_alert}" if crop_alert else None)
