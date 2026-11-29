"""World snapshots for the D3c projection goldens (WS-H). Deterministic: no clock, no RNG."""

from __future__ import annotations

from edith_common import geo
from edith_common.models import (
    Alert,
    AssetState,
    CommandProposal,
    HudEvent,
    TeammatePosition,
    Track,
)
from edith_companion.alerts import AlertEngine
from edith_companion.hud import (
    BoxView,
    FeedView,
    HudProjector,
    HudSettings,
    LinksView,
    OperatorView,
    PointView,
    ToastView,
    VoiceView,
    WorldView,
)

T0 = 1_795_000_000_000
ORIGIN = geo.SCENARIO_ORIGIN


def ll(e: float, n: float) -> tuple[float, float]:
    lat, lon, _ = geo.enu_to_lla(e, n, 0.0, ORIGIN)
    return round(lat, 7), round(lon, 7)


def asset(n: int, e: float, nn: float, mode="AUTO.LOITER", landed=False, link="ok",
          batt=80.0, task=None, dll=None) -> AssetState:
    lat, lon = ll(e, nn)
    return AssetState(
        asset_id=f"drone{n}", callsign=f"DRONE {n}", chip=f"D{n}", kind="quad",
        link={"state": link, "last_heard_ms": T0 - (6000 if link == "lost" else 100)},
        pos={"lat": lat, "lon": lon, "alt_msl_m": 270.0, "alt_agl_m": 0.0 if landed else 60.0},
        att={"roll_deg": 0, "pitch_deg": 0, "yaw_deg": 10.0 * n}, vel_ned={"n_mps": 0,
                                                                         "e_mps": 0, "d_mps": 0},
        battery_pct=batt, mode=mode, armed=not landed, landed=landed,
        failsafe={"dll_action": "return", **({"dll_countdown_s": dll} if dll is not None else {})},
        task=task or {}, sensors=[{"sensor_id": "eo0", "kind": "eo", "hfov_deg": 70, "w": 1280,
                                    "h": 720, "stream": f"video.down/drone{n}"}])


def trk(tid: str, e: float, n: float, cls="vehicle", src="machine", aff="unknown",
        status="confirmed", age_ms=0, assoc=None, first_ms=T0 - 12_000) -> Track:
    lat, lon = ll(e, n)
    return Track(track_id=tid, alias=f"contact {tid[-1]}", cls=cls, conf=0.8, hits=5, window=5,
                 geo={"lat": lat, "lon": lon, "ce_m": 14.0}, vel={"e_mps": 0, "n_mps": 0},
                 geo_quality="metric", first_seen_ms=first_ms, last_seen_ms=T0 - age_ms,
                 source_assets=["drone1"], status=status, novelty=1.0, affiliation=aff,
                 affiliation_src=src, assoc_friend_uid=assoc, cot_uid=f"EDITH-c-trk-{tid}",
                 det_ids=["d-1"])


def mate(i: int, e: float, n: float, age_ms=2000) -> TeammatePosition:
    lat, lon = ll(e, n)
    return TeammatePosition(uid=f"EDITH-SIM-tm-{i}", callsign=f"VIKING 1-{i}", team="Cyan",
                            role="Team Member", pos={"lat": lat, "lon": lon, "hae_m": 177.0},
                            course_deg=90.0, speed_mps=0.0, ts_ms=T0 - age_ms,
                            stale_ms=T0 + 120_000, source="sim")


def alrt(aid: str, tid: str | None, tier="caution", asset_id=None, label="VEHICLE",
         kind="new_contact", row2="DRONE 1 · UNKNOWN · 12 s", prox=0.5) -> Alert:
    ref = {"asset_id": asset_id} if asset_id else {"track_id": tid}
    return Alert(alert_id=aid, tier=tier, score=0.0, kind=kind, label=label, ref=ref,
                 bearing_deg=None if asset_id else 10.0, range_m=None if asset_id else 300.0,
                 row2=row2, actions=["details"] if asset_id else ["watch", "mark", "dismiss"],
                 gesture_dismiss=tier != "warning",
                 signals={"conf": 0.8, "novelty": 1.0, "proximity": prox, "closing": 0.0,
                          "recency": 1.0, "class_w": 1.0, "aoi": 0.0},
                 created_ms=T0 - 3000, expires_ms=T0 + 600_000)


def proposal(state="await_confirm", lockout_ms=0) -> CommandProposal:
    lat, lon = ll(0, 250)
    return CommandProposal(
        proposal_id="p-0001", intent_id="i-0001", asset_id="drone1",
        steps=[{"verb": "takeoff", "params": {}}, {"verb": "search", "params": {}}],
        resolved_target={"lat": lat, "lon": lon, "alt_agl_m": 60.0,
                         "mgrs": geo.to_mgrs(lat, lon, 4), "label": "NAI 1"},
        readback={"rows": ["DRONE 1 → LAUNCH + SEARCH NAI 1",
                           "16T CK 6100 3704 · 300 m sq · ALT 60 m"],
                  "spoken": "drone one launch and search NAI one"},
        checks=[], confirm_with=["voice", "touch_temple"], nonce="n", created_ms=T0 - 1000,
        lockout_until_ms=T0 + lockout_ms, expires_ms=T0 + 9000, card_shown_ms=T0 - 600,
        state=state)


OP = OperatorView(lat=ORIGIN.lat, lon=ORIGIN.lon, heading_deg=41.5, heading_unc_deg=6.0)
LINKS = LinksView(tak="ok", gps="sim", companion_battery_pct=64.0, rec=True)
NAI = PointView(ref="EDITH-POINT-NAI1", lat=ll(0, 250)[0], lon=ll(0, 250)[1], label="NAI 1")
TASKED = {"proposal_id": "p-0001", "steps": ["takeoff", "search"], "step_idx": 1,
          "status": "in_progress"}
FEED1 = FeedView(asset_id="drone1", frame_age_ms=400,
                 boxes=(BoxView(alias="contact 1", cls="vehicle",
                                bbox_norm=(0.40, 0.50, 0.08, 0.06)),))


def _world(**kw) -> WorldView:
    base = dict(ts_ms=T0, operator=OP, links=LINKS,
                assets=(asset(1, 20, 195), asset(2, -150, 60)),
                teammates=(mate(2, -100, 55), mate(3, 60, -40)), points=(NAI,),
                voice=VoiceView(state="idle", last_heard="drone one scout nai one"))
    base.update(kw)
    return WorldView(**base)


def _shown(eng: AlertEngine, now: int = T0) -> None:
    v = eng.view(now)
    if v.current:
        eng.on_hud_event(HudEvent(kind="alert_shown", ref=v.current.alert_id, ts_ms=now), now)


def scene(name: str):
    """-> (WorldView, AlertView, HudSettings) for golden `name`."""
    eng = AlertEngine(operator_id="op1")
    s = HudSettings()
    t1 = trk("t-0001", 80, 315)
    if name == "01_idle_landed":
        w = _world(assets=(asset(1, 0, -5, landed=True, mode="AUTO.LOITER"),
                           asset(2, 5, -5, landed=True)))
    elif name == "02_caution_vehicle_inset":
        w = _world(assets=(asset(1, 20, 195, mode="AUTO.MISSION", task=TASKED),
                           asset(2, -150, 60)), tracks=(t1,), feeds=(FEED1,))
        eng.offer(alrt("al-0001", "t-0001"), T0 - 3000, t1)
    elif name == "03_warning_contact_close":
        close = trk("t-0002", 30, 90, cls="person")
        w = _world(tracks=(t1, close), feeds=(FEED1,))
        eng.offer(alrt("al-0001", "t-0001"), T0 - 5000, t1)
        eng.offer(alrt("al-0002", "t-0002", tier="warning", label="PERSON",
                       kind="contact_close"), T0 - 1000, close)
    elif name == "04_flood_5_new":
        tracks = tuple(trk(f"t-001{i}", -200 + 90 * i, 300) for i in range(5))
        w = _world(tracks=tracks)
        for i, t in enumerate(tracks):
            eng.offer(alrt(f"al-001{i}", t.track_id), T0 - 8000 + 1500 * i, t)
    elif name == "05_card_lockout":
        w = _world(proposal=proposal(lockout_ms=400))
    elif name == "06_card_open_caution_queued":
        t2 = trk("t-0003", -60, 280)
        w = _world(tracks=(t1, t2), proposal=proposal(), assets=(asset(1, 0, -5, landed=True),
                                                                 asset(2, -150, 60)))
        eng.offer(alrt("al-0001", "t-0001"), T0 - 4000, t1)
        eng.set_card_open(True, T0 - 3000)
        eng.offer(alrt("al-0003", "t-0003"), T0 - 1000, t2)
    elif name == "07_stop_toast_declutter_warn":
        s.declutter = "warn"
        w = _world(tracks=(t1,), proposal=proposal(state="dispatched"), proposal_phase="acked",
                   toast=ToastView(text="ALL HOLD", tier="caution", until_ms=T0 + 2500,
                                   stop=True),
                   voice=VoiceView(state="listening", partial="drone two"))
        eng.offer(alrt("al-0001", "t-0001"), T0 - 3000, t1)    # CAUTION: hidden in warn
    elif name == "08_night_inset_request":
        s.night = True
        s.show("drone1", T0 - 4000)
        w = _world(tracks=(t1,), feeds=(FEED1,),
                   assets=(asset(1, 20, 195, mode="POSCTL.ORBIT", task=TASKED),
                           asset(2, -150, 60)))
    elif name == "09_gesture_dismiss_undo":
        w = _world(tracks=(t1,))
        eng.offer(alrt("al-0001", "t-0001"), T0 - 3000, t1)
        _shown(eng, T0 - 3000)
        eng.gesture_dismiss(T0 - 1000)
    elif name == "10_link_lost_stale_clusters":
        s.map_range_m = 1000
        many = tuple(trk(f"t-01{i:02d}", -400 + 60 * i, -300 + 20 * i) for i in range(12))
        hostile = trk("t-0200", 300, 300, src="human", aff="hostile")
        marked = trk("t-0201", -300, 200, status="marked")
        stale = trk("t-0202", 100, -600, age_ms=150_000)
        friendly = trk("t-0203", -100, 55, cls="person", assoc="EDITH-SIM-tm-2")
        w = _world(tracks=(*many, hostile, marked, stale, friendly),
                   assets=(asset(1, 20, 195, mode="AUTO.MISSION", task=TASKED),
                           asset(2, -150, 60, mode="AUTO.LOITER", link="lost", dll=4.0)),
                   teammates=(mate(2, -100, 55), mate(4, 200, -150, age_ms=45_000)),
                   links=LinksView(tak="lost", gps="sim", companion_battery_pct=41.0,
                                   data_age_ms=45_000, rec=True),
                   feeds=(FeedView(asset_id="drone1", frame_age_ms=3200),))
        eng.offer(alrt("al-0020", None, tier="warning", asset_id="drone2", label="D2 LINK",
                       kind="link_lost", row2="LINK LOST · RTL 0:04"), T0 - 2000)
    elif name == "11_card_queue_no_banner":     # BACKLOG #8: the +N has only the card to go to
        w = _world(tracks=(t1,), proposal=proposal())
        eng.set_card_open(True, T0 - 3000)
        eng.offer(alrt("al-0001", "t-0001"), T0 - 1000, t1)
    elif name == "12_card_sent_eta":            # BACKLOG #9: SENT · ETA from the cruise speed
        w = _world(proposal=proposal(state="dispatched"),
                   assets=(asset(1, -150, -900), asset(2, -150, 60)))
    else:
        raise KeyError(name)
    return w, eng.view(w.ts_ms), s


SCENES = ("01_idle_landed", "02_caution_vehicle_inset", "03_warning_contact_close",
          "04_flood_5_new", "05_card_lockout", "06_card_open_caution_queued",
          "07_stop_toast_declutter_warn", "08_night_inset_request", "09_gesture_dismiss_undo",
          "10_link_lost_stale_clusters", "11_card_queue_no_banner", "12_card_sent_eta")


def project(name: str) -> dict:
    w, av, s = scene(name)
    return HudProjector(settings=s).project_dict(w, av)
