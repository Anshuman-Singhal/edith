"""Outbound classifier coverage and gate rules (PLAN D3a, interfaces §6, C50, I1, I2, I7)."""

from __future__ import annotations

from edith_common.px4 import encode as E
from edith_common.px4 import modes as M
from edith_companion.assets.outbound import CONFIG, MOTION, SAFE, OutboundGate, classify
from pymavlink.dialects.v20 import common as mavlink

mav = mavlink.MAVLink(None, srcSystem=245, srcComponent=190)
T = 1


def every_adapter_message():
    """Every message type/command the AssetAdapter can emit, with its expected class."""
    item = E.search_mission([(40.07, -88.63, 60.0)], takeoff_alt_rel_m=60.0)[0]
    fence = E.fence_items([(40.07, -88.63), (40.08, -88.63), (40.08, -88.62)])[0]
    MF = E.MISSION_TYPE_FENCE
    return [
        (E.gcs_heartbeat(mav), CONFIG),
        (E.arm(mav, T), MOTION),
        (E.takeoff(mav, T, 270.0), MOTION),
        (E.reposition(mav, T, 40.07, -88.63, 270.0), MOTION),
        (E.orbit(mav, T, 40.07, -88.63, 270.0, 50.0), MOTION),
        (E.mission_start(mav, T), MOTION),
        (E.rtl(mav, T), MOTION),
        (E.land(mav, T), MOTION),
        (E.change_speed(mav, T, 5.0), MOTION),
        (E.set_mode(mav, T, M.AUTO_RTL), MOTION),
        (E.hold(mav, T), SAFE),
        (E.message_interval(mav, T, 33, 100000), CONFIG),
        (E.mission_count(mav, T, 3), MOTION),
        (item.to_msg(mav, T), MOTION),
        (E.mission_clear_all(mav, T), MOTION),
        (E.mission_count(mav, T, 3, MF), CONFIG),
        (fence.to_msg(mav, T), CONFIG),
        (E.mission_clear_all(mav, T, MF), CONFIG),
        (mav.mission_request_list_encode(T, 1, MF), CONFIG),
        (mav.mission_request_int_encode(T, 1, 0, MF), CONFIG),
        (mav.mission_ack_encode(T, 1, 0, MF), CONFIG),
        (E.param_set(mav, T, "GF_ACTION", 1), CONFIG),
        (E.param_request_read(mav, T, "GF_ACTION"), CONFIG),
    ]


def test_every_adapter_message_classified():
    for msg, want in every_adapter_message():
        assert classify(msg) == want, (msg.get_type(), getattr(msg, "command", None))


def test_adapter_source_has_no_unlisted_builder():
    """Every E.<builder>/mav.<x>_encode the adapter calls is in the coverage list above."""
    import re
    from pathlib import Path

    import edith_companion.assets.adapter as ad

    src = Path(ad.__file__).read_text()
    used = set(re.findall(r"E\.(\w+)\(self\.mav", src)) | set(re.findall(r"mav\.(\w+_encode)",
                                                                         src))
    covered = {"gcs_heartbeat", "arm", "takeoff", "reposition", "orbit", "mission_start", "rtl",
               "land", "hold", "mission_count", "param_set", "param_request_read",
               "mission_request_list_encode", "mission_request_int_encode", "mission_ack_encode"}
    assert used <= covered, used - covered


def test_unlisted_dropped_and_logged():
    logged = []
    bus = type("B", (), {"publish": lambda s, t, m: logged.append((t, m))})()
    g = OutboundGate("drone1", bus=bus, armed=False)
    for msg in (mav.manual_control_encode(1, 0, 0, 500, 0, 0),
                mav.set_position_target_local_ned_encode(0, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0,
                                                         0, 0, 0, 0, 0),
                E.command_int(mav, T, 183, p1=1, p2=1500),  # DO_SET_SERVO
                mav.mission_request_list_encode(T, 1, 0)):  # mission-type read: not used
        d = g.check(msg)
        assert not d.allowed and d.cls is None
    assert len(logged) == 4 and all(t == "outbound.blocked" for t, _ in logged)


def test_param_set_while_armed_blocked():
    g = OutboundGate("drone1", armed=True)
    assert not g.check(E.param_set(mav, T, "GF_ACTION", 1)).allowed
    assert not g.check(E.fence_items([(40.0, -88.0)] * 3)[0].to_msg(mav, T)).allowed
    assert g.check(E.gcs_heartbeat(mav)).allowed  # heartbeat any time
    assert g.check(E.message_interval(mav, T, 33, 100000)).allowed
    g.armed = None  # not heard yet: treated as armed
    assert not g.check(E.param_set(mav, T, "GF_ACTION", 1)).allowed
    g.armed = False
    assert g.check(E.param_set(mav, T, "GF_ACTION", 1)).allowed


def test_motion_needs_dispatched_confirmed_proposal_after_stop():
    g = OutboundGate("drone1", armed=False)
    rtl = E.rtl(mav, T)
    assert not g.check(rtl).allowed                       # I1/I2: no proposal
    assert not g.check(rtl, "p1").allowed                 # not dispatched
    g.dispatch("p1", 1000)
    assert g.check(rtl, "p1").allowed
    assert not g.check(rtl, "p2").allowed
    g.note_stop(1500)                                     # I7
    assert not g.check(rtl, "p1").allowed
    g.dispatch("p0", 1400)                                # confirmed before the stop
    assert not g.check(rtl, "p0").allowed
    g.dispatch("p3", 1501)
    assert g.check(rtl, "p3").allowed
    assert g.check(E.hold(mav, T)).allowed                # SAFE always ...
    g.link_state = "lost"
    assert not g.check(E.hold(mav, T)).allowed            # ... but never for a lost link


def test_agrees_with_shared_table():
    from edith_common.px4.classify import classify as shared

    for msg, want in every_adapter_message():
        s = shared(msg)
        assert s in (want, None), msg.get_type()
