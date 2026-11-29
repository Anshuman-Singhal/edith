"""Hypothesis round-trips: numbers and MGRS through normalizer + parser (D4)."""

from __future__ import annotations

from edith_common.geo import enu_to_lla, from_mgrs, lla_to_enu, to_mgrs
from edith_companion.intent import interpret, normalize, summarize
from gen_fixtures import DIG, words_digits, words_std
from hypothesis import given, settings
from hypothesis import strategies as st
from intent_fixtures import gazetteer, origin, parse_ctx

FAST = settings(max_examples=150, deadline=None)
NATO = {"T": "tango", "C": "charlie", "K": "kilo"}


@FAST
@given(st.integers(min_value=0, max_value=9999))
def test_number_words_roundtrip(n):
    toks = normalize(f"altitude {words_std(n)}", "spoken", gazetteer()).tokens
    assert toks == ["altitude", str(n)]


@FAST
@given(st.integers(min_value=0, max_value=99999))
def test_digit_words_roundtrip(n):
    s = str(n)
    toks = normalize(f"radius {words_digits(s, niner=n % 2 == 0)}", "spoken", gazetteer()).tokens
    assert toks == ["radius", s]


@FAST
@given(st.integers(min_value=0, max_value=9999), st.sampled_from(["", " m", " meters", "m"]))
def test_written_number_roundtrip(n, unit):
    text = (f"{n:,}" if n >= 1000 and n % 2 else str(n)) + unit
    assert normalize(f"Altitude {text}.", "written", gazetteer()).tokens == ["altitude", str(n)]


@FAST
@given(st.integers(min_value=1, max_value=99))
def test_km_roundtrip(tenths):
    m = tenths * 100
    whole, frac = divmod(tenths, 10)
    spoken = f"{words_std(whole)} point {DIG[frac]} k" if frac else f"{words_std(whole)} k"
    written = f"{whole}.{frac}k" if frac else f"{whole} km"
    assert normalize(f"radius {spoken}", "spoken").tokens == ["radius", str(m)]
    assert normalize(f"radius {written}", "written").tokens == ["radius", str(m)]


@FAST
@given(st.integers(min_value=30, max_value=300), st.integers(min_value=1, max_value=12),
       st.sampled_from(["spoken", "written"]))
def test_parser_number_slots(radius, hour, profile):
    if profile == "spoken":
        text = f"drone two orbit {words_std(hour)} o'clock {words_std(radius * 2)} radius {words_std(radius)}"
    else:
        text = f"Drone 2 orbit {hour}:00 {radius * 2}, radius {radius}."
    got = summarize(interpret(text, profile, parse_ctx()))
    assert got["target"] == {"kind": "clock_range", "clock": hour, "range_m": radius * 2}
    assert got["params"] == {"radius_m": radius}


@FAST
@given(st.floats(min_value=-2500, max_value=2500), st.floats(min_value=-2500, max_value=2500),
       st.sampled_from([2, 3, 4, 5]), st.booleans(), st.sampled_from(["spoken", "written"]))
def test_mgrs_roundtrip(e, n, digits, with_gzd, profile):
    lat, lon, _ = enu_to_lla(e, n, 0.0, origin())
    mg = to_mgrs(lat, lon, digits)  # e.g. 16TCK61423705
    assert mg.startswith("16TCK")
    body = mg[5:]
    if profile == "spoken":
        gz = ("one six " + " ".join(NATO[c] for c in "TCK") + " ") if with_gzd else ""
        text = f"drone one orbit grid {gz}{words_digits(body)}"
    else:
        gz = "16T CK " if with_gzd else ""
        half = len(body) // 2
        text = f"Drone 1 orbit grid {gz}{body[:half]} {body[half:]}."
    got = summarize(interpret(text, profile, parse_ctx()))
    assert got.get("target") == {"kind": "grid", "mgrs": mg}, (text, got)
    # and back: from_mgrs lands inside (corner or centre of) the same grid cell
    la2, lo2 = from_mgrs(mg)
    e2, n2, _ = lla_to_enu(la2, lo2, 0.0, origin())
    cell = 10 ** (5 - digits)
    assert abs(e - e2) <= cell + 1.0 and abs(n - n2) <= cell + 1.0
