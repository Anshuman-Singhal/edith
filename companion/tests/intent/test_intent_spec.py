"""D4 acceptance bullets and the voice §4 golden examples (canonical read-back rows)."""

from __future__ import annotations

import pytest
from edith_common.geo import to_mgrs
from edith_companion.intent import interpret, summarize
from edith_companion.intent.lexicon import REJECTED_LEXICON
from edith_companion.intent.normalize import normalize
from edith_companion.intent.resolver import mgrs8, resolve
from intent_fixtures import enu, gazetteer, parse_ctx, resolve_ctx

PROFILES = ("spoken", "written")


def run(text, profile="spoken"):
    return summarize(interpret(text, profile, parse_ctx()))


# ---- rejected lexicon (all 19, both profiles) ---------------------------------------------
def test_lexicon_has_19_entries():
    assert len(REJECTED_LEXICON) == 19


@pytest.mark.parametrize("word", REJECTED_LEXICON)
@pytest.mark.parametrize("profile", PROFILES)
def test_rejected_lexicon(word, profile):
    for text in (word, f"drone one {word} the vehicle", f"Drone 2 {word} contact 3.",
                 f"drone two {word} grid six one four two three seven zero five"):
        got = run(text, profile)
        assert got == {"result": "rejected", "reason": "Unsupported command"}, text


@pytest.mark.parametrize("text", ["repeat", "repeat that", "Repeat.", "drone two repeat"])
@pytest.mark.parametrize("profile", PROFILES)
def test_repeat_is_not_say_again(text, profile):
    intent = interpret(text, profile, parse_ctx())
    assert intent.result != "ok"
    assert intent.parsed is None                     # nullable for non-ok results


def test_say_again_response():
    assert run("say again") == {"result": "ok", "kind": "response", "verb": "say_again"}


# ---- stops ---------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text,scope",
    [("abort abort", "all"), ("stop, stop", "all"), ("all stop", "all"),
     ("drone two hold position", "drone2"), ("all drones hold", "all")],
)
@pytest.mark.parametrize("profile", PROFILES)
def test_stop_variants(text, scope, profile):
    got = run(text, profile)
    assert got["kind"] == "safety_stop" and got["asset_ref"] == scope and got["stop_via"] == "grammar"


@pytest.mark.parametrize("profile", PROFILES)
def test_spotted_stop_scoped(profile):
    for text in ("drone two orbit two o'clock abort", "drone two orbit uh, abort",
                 "drone two orbit grid six one abort"):
        got = run(text, profile)
        assert got == {"result": "ok", "kind": "safety_stop", "verb": "hold", "asset_ref": "drone2",
                       "stop_via": "spotting"}, text


@pytest.mark.parametrize("profile", PROFILES)
def test_abort_dont_fire_is_stop(profile):
    got = run("abort, don't fire", profile)
    assert got["kind"] == "safety_stop" and got["asset_ref"] == "all"


def test_stop_beats_mixed_numbers():
    assert run("drone two orbit six 1 four abort")["kind"] == "safety_stop"


# ---- follow / mixed / grid / written forms -------------------------------------------------
@pytest.mark.parametrize("profile", PROFILES)
def test_follow_contact_rejected(profile):
    for text in ("drone one follow contact two", "drone one follow the vehicle"):
        assert run(text, profile) == {"result": "rejected",
                                      "reason": "Follow is for friendly positions only"}


def test_follow_teammate_ok():
    got = run("drone one follow viking one two")
    assert got["verb"] == "follow" and got["target"] == {"kind": "teammate", "uid": "VIKING 1-2"}


@pytest.mark.parametrize("text", ["drone two orbit grid six 1 four two three seven zero five",
                                  "drone one orbit two o'clock 4 hundred",
                                  "drone two overwatch my position radius one 5 zero"])
def test_mixed_number_styles_rejected_spoken(text):
    assert run(text, "spoken") == {"result": "rejected", "reason": "Mixed number styles"}


@pytest.mark.parametrize("profile", PROFILES)
def test_seven_digit_grid_say_again(profile):
    text = ("drone two orbit grid six one four two three seven zero" if profile == "spoken"
            else "Drone 2 orbit grid 6142370.")
    assert run(text, profile) == {"result": "say_again", "slot": "grid"}


def test_written_clock_and_letter_digit_forms():
    g = gazetteer()
    assert normalize("Drone 2 orbit 2:00 400", "written", g).text == "drone 2 orbit 2 o'clock 400"
    assert normalize("Drone 2 Orbit 2, a clock 400.", "written", g).text == "drone 2 orbit 2 o'clock 400"
    assert normalize("Drone 1 scout and i1.", "written", g).text == "drone 1 scout @nai_1"
    assert normalize("D2 land", "written", g).text == "drone 2 land"
    assert normalize("drone two land", "spoken", g).text == "drone 2 land"


# ---- voice §4 goldens: utterance -> read-back rows -----------------------------------------
GOLDEN = [
    ("drone one scout N A I one", "Drone 1 scout and i1.", {"drone1": True},
     "DRONE 1 → LAUNCH + SEARCH NAI 1", "16T CK 6100 3704 · 300 m sq · ALT 60 m"),
    ("drone two overwatch my position radius one five zero",
     "Drone 2 overwatch my position. Radius 150.", {"drone2": True},
     "DRONE 2 → LAUNCH + OBSERVE ME", "R 150 m · ALT 60 m"),
    ("drone two orbit two o'clock four hundred", "Drone 2 Orbit 2, a clock 400.", {},
     "DRONE 2 → ORBIT BRG 062 400 m", None),
    ("drone one orbit grid six one four two three seven zero five", "Drone 1 Orbit Grid 6 1423705", {},
     "DRONE 1 → ORBIT GRID", "16T CK 6142 3705 · R 100 m · ALT 60 m"),
    ("drone two watch contact three", "Drone 2 watch contact 3.", {},
     "DRONE 2 → OBSERVE CONTACT 3", "FIXED AT CONFIRM · R 100 m · ALT 60 m"),
]


@pytest.mark.parametrize("spoken,written,landed,row_a,row_b", GOLDEN)
def test_golden_readback(spoken, written, landed, row_a, row_b):
    for text, prof in ((spoken, "spoken"), (written, "written")):
        intent = interpret(text, prof, parse_ctx())
        res = resolve(intent, resolve_ctx(landed))
        assert res.result == "ok", (text, res)
        assert res.rows[0] == row_a
        if row_b is None:  # clock+range: MGRS comes from the geo module (voice §4)
            import math

            brg = math.radians(62.0)
            lat, lon = enu(-20 + 400 * math.sin(brg), -15 + 400 * math.cos(brg))
            row_b = f"{mgrs8(to_mgrs(lat, lon, 5))} · R 100 m · ALT 60 m"
        assert res.rows[1] == row_b


def test_observe_contact_frozen_from_track():
    res = resolve(interpret("drone two watch contact three", "spoken", parse_ctx()), resolve_ctx())
    assert res.resolved_target["frozen_from_track"] == "trk-0003"
    assert [s["verb"] for s in res.steps] == ["observe"]


def test_the_vehicle_resolves_only_if_unique():
    res = resolve(interpret("drone two watch the vehicle", "spoken", parse_ctx()), resolve_ctx())
    assert res.result == "ok" and res.resolved_target["frozen_from_track"] == "trk-0003"
    ctx = resolve_ctx()
    ctx.tracks["contact 9"]["cls"] = "vehicle"
    res = resolve(interpret("drone two watch the vehicle", "spoken", parse_ctx()), ctx)
    assert res.result == "say_again"


def test_rtl_needs_proposal():
    intent = interpret("drone two return", "spoken", parse_ctx())
    res = resolve(intent, resolve_ctx())
    assert intent.result == "ok" and intent.parsed.kind == "command" and res.steps[0]["verb"] == "rtl"


def test_relative_and_teammate_resolution():
    ctx = resolve_ctx()
    res = resolve(interpret("drone one go to two hundred meters north of nai one", "spoken", parse_ctx()), ctx)
    lat, lon = enu(0, 450)
    assert abs(res.resolved_target["lat"] - lat) < 1e-6 and abs(res.resolved_target["lon"] - lon) < 1e-6
    assert res.rows[0] == "DRONE 1 → GO TO NAI 1 N 200 m"
    res = resolve(interpret("drone one follow viking one two", "spoken", parse_ctx()), ctx)
    assert res.rows == ["DRONE 1 → FOLLOW VIKING 1-2", "PLI · STANDOFF 30 m · ALT 60 m"]
    ctx.teammates["VIKING 1-2"]["age_s"] = 45.0
    res = resolve(interpret("drone one follow viking one two", "spoken", parse_ctx()), ctx)
    assert res.result == "rejected"


def test_clock_uses_heading_snapshot():
    intent = interpret("drone two orbit twelve o'clock five hundred", "spoken", parse_ctx())
    intent.heading_snapshot_deg = 90.0
    res = resolve(intent, resolve_ctx())
    assert res.rows[0] == "DRONE 2 → ORBIT BRG 090 500 m"
    lat, lon = enu(-20 + 500, -15)
    assert abs(res.resolved_target["lat"] - lat) < 1e-5 and abs(res.resolved_target["lon"] - lon) < 1e-5


@pytest.mark.parametrize("text", ["uh confirm", "you confirm", "yeah confirm", "confirmed", "yes",
                                  "okay", "roger"])
def test_fillers_never_make_a_confirm(text):
    """Filler dropping applies only before a callsign, so no lure normalizes to `confirm`."""
    assert normalize(text, "written").text != "confirm"
    assert run(text, "written").get("verb") != "confirm"


def test_moonshine_leading_filler_before_callsign():
    assert run("you Drone 1 RTB", "written")["verb"] == "rtl"
    assert run("Yeah Drone 2 land.", "written")["asset_ref"] == "drone2"
