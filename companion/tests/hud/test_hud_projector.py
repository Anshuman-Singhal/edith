"""D3c HUD projector tests: goldens, I6 (Hypothesis), declutter, inset policy, text fit.

Regenerate goldens: `EDITH_REGEN_GOLDENS=1 uv run pytest companion/tests/hud -q`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from _h_scenes import OP, SCENES, T0, _world, alrt, asset, mate, project, proposal, scene, trk
from edith_common import geo, schema
from edith_companion.alerts import AlertEngine, row2
from edith_companion.hud import FeedView, HudProjector, HudSettings, ToastView, VoiceView
from edith_companion.hud import textfit as tf
from edith_companion.hud.projector import track_kind
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

GOLDEN = Path(__file__).parent / "golden"


# ---------------------------------------------------------------- goldens
@pytest.mark.golden
@pytest.mark.parametrize("name", SCENES)
def test_projection_golden(name):
    body = project(name)
    schema.validate("HudState", body)
    path = GOLDEN / f"{name}.json"
    text = json.dumps(body, indent=2, ensure_ascii=False) + "\n"
    if os.environ.get("EDITH_REGEN_GOLDENS"):
        GOLDEN.mkdir(exist_ok=True)
        path.write_text(text)
    assert path.exists(), f"missing golden {path}; run with EDITH_REGEN_GOLDENS=1"
    assert json.loads(path.read_text()) == body


def test_golden_scene_semantics():
    g = {n: project(n) for n in SCENES}
    assert "alert" not in g["01_idle_landed"] and "inset" not in g["01_idle_landed"]
    a2 = g["02_caution_vehicle_inset"]
    assert a2["alert"]["row3"] == "say WATCH · MARK · DISMISS"
    assert a2["inset"]["crop_stream"] == "video.crop/al-0001"
    w3 = g["03_warning_contact_close"]["alert"]
    assert w3["tier"] == "warning" and w3["gesture_dismiss"] is False
    assert w3["queue"] == {"count": 1, "warning": 0, "caution": 1, "advisory": 0}
    f4 = g["04_flood_5_new"]["alert"]
    assert f4["label"] == "5 NEW" and f4["bearing_deg"] is None
    assert g["05_card_lockout"]["proposal"]["state"] == "lockout"
    assert g["05_card_lockout"]["voice"]["state"] == "await_confirm"
    c6 = g["06_card_open_caution_queued"]
    assert c6["proposal"]["state"] == "await_confirm" and c6["alert"]["queue"]["caution"] == 1
    # the card covers the banner: its +N counts every alert behind it, the covered one included
    assert c6["proposal"]["queue"] == {"count": 2, "warning": 0, "caution": 2, "advisory": 0}
    c11 = g["11_card_queue_no_banner"]
    assert "alert" not in c11
    assert c11["proposal"]["queue"] == {"count": 1, "warning": 0, "caution": 1, "advisory": 0}
    assert "queue" not in g["05_card_lockout"]["proposal"]
    e12 = g["12_card_sent_eta"]["proposal"]
    d1 = scene("12_card_sent_eta")[0].asset("drone1")
    tgt = proposal().resolved_target
    dist = geo.range_m(d1.pos.lat, d1.pos.lon, tgt.lat, tgt.lon)
    assert e12["state"] == "sent" and e12["eta_s"] == round(dist / HudSettings().cruise_mps)
    assert 90 <= e12["eta_s"] <= 150                       # "SENT · ETA 2 min"
    assert all("eta_s" not in g[n].get("proposal", {}) for n in SCENES if n != "12_card_sent_eta")
    s7 = g["07_stop_toast_declutter_warn"]
    assert s7["toast"]["text"] == "ALL HOLD" and s7["voice"]["state"] == "listening"
    assert s7["proposal"]["state"] == "acked" and "alert" not in s7
    assert "queue" not in s7["proposal"]            # its CAUTION is a tier `warn` hides
    n8 = g["08_night_inset_request"]
    assert n8["mode"] == "night" and n8["inset"]["pinned"] is True
    u9 = g["09_gesture_dismiss_undo"]
    assert u9["undo"]["alert_id"] == "al-0001" and u9["toast"]["text"].startswith("DISMISSED")
    l10 = g["10_link_lost_stale_clusters"]
    assert l10["alert"]["label"] == "D2 LINK" and l10["alert"]["range_m"] is None
    assert l10["minimap"]["clusters"] and len(l10["minimap"]["entities"]) <= 12
    assert l10["inset"]["label"] == "D1 · FROZEN 3s"
    refs = {e["ref"]: e for e in l10["minimap"]["entities"]}
    assert refs["t-0200"]["kind"] == "hostile" and "t-0203" not in refs     # C52 friend-assoc
    assert {c["ref"]: c["style"] for c in l10["tape"]["carets"]}["t-0200"] == "warning"


# ---------------------------------------------------------------- I6 (Hypothesis)
_track = st.builds(
    lambda i, e, n, cls, src, aff, status, assoc, age: trk(
        f"t-h{i}", e, n, cls=cls, src=src, aff=aff if src == "human" else "unknown",
        status=status, assoc="EDITH-SIM-tm-2" if assoc else None, age_ms=age),
    st.integers(0, 10_000), st.floats(-1500, 1500), st.floats(-1500, 1500),
    st.sampled_from(["person", "vehicle", "other"]), st.sampled_from(["machine", "human"]),
    st.sampled_from(["unknown", "friend", "neutral", "hostile"]),
    st.sampled_from(["new", "confirmed", "watched", "marked", "dismissed", "lost"]),
    st.booleans(), st.integers(0, 400_000))


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(tracks=st.lists(_track, max_size=16, unique_by=lambda t: t.track_id),
       forged=st.booleans(), declutter=st.sampled_from(["full", "min", "warn"]),
       alert_idx=st.integers(0, 15))
def test_i6_every_projected_entity(tracks, forged, declutter, alert_idx):
    if forged and tracks:   # a buggy producer: machine source claiming hostile (model bypassed)
        tracks[0] = tracks[0].model_copy(update={"affiliation_src": "machine",
                                                 "affiliation": "hostile"})
    eng = AlertEngine()
    if tracks:
        t = tracks[alert_idx % len(tracks)]
        eng.offer(alrt("al-h", t.track_id, tier="warning", label="PERSON",
                       kind="contact_close"), T0, t)
    w = _world(tracks=tuple(tracks))
    body = HudProjector(settings=HudSettings(declutter=declutter, map_range_m=2000)) \
        .project_dict(w, eng.view(T0))
    schema.validate("HudState", body)
    by_id = {t.track_id: t for t in tracks}
    for e in body["minimap"]["entities"]:
        t = by_id.get(e["ref"])
        if t is None:
            assert e["kind"] != "hostile"
            continue
        assert t.assoc_friend_uid is None and t.status != "dismissed"
        assert e["kind"] == track_kind(t)
        if t.affiliation_src == "machine":
            assert e["kind"] == "unknown"
    for c in body["tape"]["carets"]:
        t = by_id.get(c["ref"])
        if t is not None and t.affiliation_src == "machine":
            assert c["style"] == "unknown"
    if "alert" in body and body["alert"]["alert_id"] == "al-h":
        t = by_id[eng.view(T0).current.ref.track_id]
        if t.affiliation_src == "machine":
            assert "UNKNOWN" in body["alert"]["row2"]


# ---------------------------------------------------------------- declutter
def test_no_declutter_level_hides_card_stop_voice_warning():
    t1, t2 = trk("t-0001", 80, 315), trk("t-0002", 30, 90, cls="person")
    for level in ("full", "min", "warn"):
        eng = AlertEngine()
        eng.offer(alrt("al-w", "t-0002", tier="warning", label="PERSON", kind="contact_close"),
                  T0 - 100, t2)
        w = _world(tracks=(t1, t2),
                   proposal=proposal(),
                   toast=ToastView(text="D2 HOLD NOT SENT · LINK", tier="caution",
                                   until_ms=T0 + 1000, stop=True),
                   voice=VoiceView(state="processing"))
        b = HudProjector(settings=HudSettings(declutter=level)).project_dict(w, eng.view(T0))
        assert b["alert"]["tier"] == "warning", level
        assert b["proposal"]["proposal_id"] == "p-0001", level
        assert b["toast"]["text"] == "D2 HOLD NOT SENT · LINK", level
        assert b["voice"]["state"] == "processing", level
        assert "t-0002" in {e["ref"] for e in b["minimap"]["entities"]}


def test_declutter_hides_lower_tiers():
    t1 = trk("t-0001", 80, 315)
    for level, visible in (("full", True), ("min", True), ("warn", False)):
        eng = AlertEngine()
        eng.offer(alrt("al-c", "t-0001"), T0, t1)
        b = HudProjector(settings=HudSettings(declutter=level)).project_dict(
            _world(tracks=(t1,)), eng.view(T0))
        assert ("alert" in b) is visible


# ---------------------------------------------------------------- inset policy
def _inset(world, eng=None, **s):
    return HudProjector(settings=HudSettings(**s)).project_dict(
        world, (eng or AlertEngine()).view(T0)).get("inset")


def test_inset_policy():
    feed = FeedView(asset_id="drone1", frame_age_ms=200)
    t1 = trk("t-0001", 80, 315)
    assert _inset(_world(feeds=(feed,))) is None                        # untasked, no alert
    tasked = {"proposal_id": "p-1", "steps": ["orbit"], "status": "in_progress"}
    w = _world(feeds=(feed,), assets=(asset(1, 20, 195, task=tasked), asset(2, 0, 0)))
    assert _inset(w)["stream"] == "video.down/drone1"
    assert _inset(w, hide_feed=True) is None
    for status, idx, shown in (("arm completed", 0, True), ("search in_progress", 1, True),
                               ("search completed", 1, False), ("search failed", 1, False)):
        t = {"proposal_id": "p-2", "steps": ["takeoff", "search"], "step_idx": idx,
             "status": status}                     # AssetPorts' "<verb> <status>" (R2-3)
        w = _world(feeds=(feed,), assets=(asset(1, 20, 195, task=t),))
        assert (_inset(w) is not None) is shown, status
    eng = AlertEngine()
    eng.offer(alrt("al-1", "t-0001"), T0, t1)
    ins = _inset(_world(tracks=(t1,), feeds=(feed,)), eng)
    assert ins["crop_stream"] == "video.crop/al-1" and ins["label"] == "D1 · LIVE · 0.2s"
    assert _inset(_world(tracks=(t1,), feeds=(feed,)), eng, night=True) is None
    s = HudSettings(night=True)
    s.show("drone1", T0 - 9_000)
    assert HudProjector(settings=s).project_dict(_world(feeds=(feed,))).get("inset")
    s.show("drone1", T0 - 10_000)                                       # night auto-close
    assert HudProjector(settings=s).project_dict(_world(feeds=(feed,))).get("inset") is None


def test_minimap_stale_and_removed():
    w = _world(teammates=(mate(2, 10, 10, age_ms=31_000), mate(3, 20, 20, age_ms=130_000),
                          mate(4, 30, 30, age_ms=300_000)))
    ents = {e["ref"]: e for e in HudProjector().project_dict(w)["minimap"]["entities"]}
    assert ents["EDITH-SIM-tm-2"]["stale"] and "last known" not in ents["EDITH-SIM-tm-2"]["label"]
    assert ents["EDITH-SIM-tm-3"]["label"] == "1-3 · last known 2m"
    assert "EDITH-SIM-tm-4" not in ents
    assert ents["self"]["heading_deg"] == OP.heading_deg


# ---------------------------------------------------------------- text fit (hud.md §3)
needs_font = pytest.mark.skipif(not tf.has_font(), reason="B612-Bold.ttf not found "
                                "(set EDITH_B612_TTF)")


@needs_font
def test_row2_templates_and_rows_fit():
    for s in row2.SAMPLES:
        assert tf.width_px(s, 20) <= tf.ROW2_MAX, s
    long = "DRONE 1 · UNKNOWN · " + "X" * 60
    fitted = tf.fit(long, 20, tf.ROW2_MAX)
    assert fitted.endswith("…") and tf.width_px(fitted, 20) <= tf.ROW2_MAX
    for lab in ("PERSON", "VEHICLE", "GEOFENCE", "TEAMMATE", "D9 LINK", "TAK LINK", "D9 BATT",
                "D9 TASK", "99 NEW"):
        assert tf.width_px(lab, 28) <= tf.LABEL_MAX, lab


@needs_font
def test_projected_rows_measured():
    t1 = trk("t-0001", 80, 315)
    eng = AlertEngine()
    a = alrt("al-1", "t-0001")
    eng.offer(a.model_copy(update={"actions": ["watch", "mark", "dismiss", "say_again",
                                               "details"]}), T0, t1)
    p = proposal()
    p = p.model_copy(update={"readback": p.readback.model_copy(
        update={"rows": ["DRONE 1 → " + "LAUNCH + SEARCH " * 6, "short"]})})
    b = HudProjector().project_dict(_world(tracks=(t1,), proposal=p), eng.view(T0))
    assert tf.width_px(b["alert"]["row2"], 20) <= tf.ROW2_MAX
    assert tf.width_px(b["alert"]["row3"], 20) <= tf.ROW3_MAX
    assert all(tf.width_px(r, 20) <= tf.CARD_MAX for r in b["proposal"]["rows"])
    assert b["proposal"]["rows"][0].endswith("…")


def test_scene_helper_roundtrip():
    w, av, s = scene("02_caution_vehicle_inset")
    assert av.current is not None and w.feed("drone1") is not None and s.declutter == "full"


def test_hud_map_cmd_uses_range_and_accepts_the_old_verb():
    s = HudSettings()
    assert s.apply_cmd("map", {"range_m": 1000.0}) and s.map_range_m == 1000
    assert s.apply_cmd("map_250", {}) and s.map_range_m == 250       # pre-range_m form
    assert not s.apply_cmd("night_mode", {})
    with pytest.raises(ValueError):
        s.apply_cmd("map", {"range_m": 300})                          # MAP_RANGES_M check
