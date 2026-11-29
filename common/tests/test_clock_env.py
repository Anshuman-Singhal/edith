"""STK-17: a scaled clock with no shared T0 is loud, a shared one (or speed 1) is quiet."""

from __future__ import annotations

from edith_common.clock import ScaledClock


def test_speed_without_t0_warns(caplog):
    with caplog.at_level("WARNING", logger="edith.clock"):
        c = ScaledClock.from_env({"EDITH_SPEED": "4"})
    assert c.speed == 4.0 and "without EDITH_T0_NS" in caplog.text


def test_t0_and_speed_or_speed_one_do_not_warn(caplog):
    with caplog.at_level("WARNING", logger="edith.clock"):
        ScaledClock.from_env(ScaledClock.env(1795000000000000000, 4))
        ScaledClock.from_env({"EDITH_SPEED": "1.0"})
        ScaledClock.from_env({})
    assert caplog.text == ""
