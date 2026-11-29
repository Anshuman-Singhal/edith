import math

import pytest
from edith_common.geo import enu_to_lla
from edith_common.px4 import encode as E
from edith_common.px4 import modes as M
from edith_sim.mock import InProcLink, MockVehicle
from edith_sim.profile import load_profile


@pytest.fixture
def vl():
    v = MockVehicle(load_profile(), instance=0, seed=1)
    return v, InProcLink(v)


def modes_of(v):
    return [x["mode"] for x in v.trace if x["ev"] == "mode"]


def fly_up(v, L, t=0.0, alt=60.0):
    L.heartbeat(t)
    assert L.command(E.arm(L.mav, L.tsys), t) == 0
    assert L.command(E.takeoff(L.mav, L.tsys, v.origin.alt_msl_m + alt), t) == 0
    for k in range(int(t) + 1, int(t) + 26):
        L.heartbeat(k)
    assert v.mode == M.AUTO_LOITER and v.u == pytest.approx(alt)
    return int(t) + 25


def lla(v, e, n):
    lat, lon, _ = enu_to_lla(e, n, 0, v.origin)
    return lat, lon


def test_heartbeat_identity(vl):
    v, L = vl
    v.telemetry_on = True
    v.advance(1.0)
    hb = [m for m in L.recv() if m.get_type() == "HEARTBEAT"]
    assert hb and hb[0].autopilot == 12 and hb[0].type == 2
    assert hb[0].get_srcSystem() == 1 and hb[0].custom_mode == M.AUTO_LOITER
    types = {m.get_type() for m in L.received}
    assert {"GLOBAL_POSITION_INT", "ATTITUDE", "SYS_STATUS", "EXTENDED_SYS_STATE"} <= types


def test_orbit_and_reposition_modes(vl):
    v, L = vl
    t = fly_up(v, L)
    lat, lon = lla(v, 100, 0)
    assert L.command(E.orbit(L.mav, 1, lat, lon, 270, 50), t) == 0
    assert v.mode == M.POSCTL_ORBIT
    for k in range(t, t + 60):
        L.heartbeat(k)
    assert math.dist((v.e, v.n), (100, 0)) == pytest.approx(50, abs=1.0)
    lat, lon = lla(v, 0, 50)
    assert L.command(E.reposition(L.mav, 1, lat, lon, 260), t + 60) == 0
    assert v.mode == M.AUTO_LOITER
    for k in range(t + 60, t + 90):
        L.heartbeat(k)
    assert (v.e, v.n) == pytest.approx((0, 50), abs=0.1) and v.u == pytest.approx(50)
    assert E.goto_completed(math.dist((v.e, v.n), (0, 50)), v.mode)


def test_rtl_land_disarm(vl):
    v, L = vl
    t = fly_up(v, L)
    assert L.command(E.rtl(L.mav, 1), t) == 0
    for k in range(t, t + 100):
        L.heartbeat(k)
    assert modes_of(v)[-2:] == ["AUTO.RTL", "AUTO.LAND"]
    assert v.landed and not v.armed
    assert [x["ev"] for x in v.trace if x["ev"] in ("landed", "disarmed")] == ["landed", "disarmed"]


def test_land_command_and_ground_denials(vl):
    v, L = vl
    L.heartbeat(0)
    assert L.command(E.orbit(L.mav, 1, 40.07, -88.63, 270, 50), 0) == E.RESULT_DENIED
    assert L.command(E.takeoff(L.mav, 1, 270), 0) == E.RESULT_DENIED  # not armed
    t = fly_up(v, L, 1)
    assert L.command(E.land(L.mav, 1), t) == 0 and v.mode == M.AUTO_LAND


def test_armed_idle_disarms_at_10s(vl):
    v, L = vl
    L.heartbeat(0)
    L.command(E.arm(L.mav, 1), 0.0)
    v.advance(9.9)
    assert v.armed
    v.advance(10.02)
    assert not v.armed
    last = [x for x in v.trace if x["ev"] != "pose"][-1]
    assert last["ev"] == "disarmed" and last["reason"] == "auto_disarm_preflight"


def test_disarmed_takes_no_dll_action(vl):
    v, L = vl
    L.heartbeat(0)
    v.advance(120)
    assert modes_of(v) == [] and v.mode == M.AUTO_LOITER


def test_dll_hold_then_rtl_persists_then_hold_accepted(vl):
    v, L = vl
    lat, lon = lla(v, 200, 0)
    t = fly_up(v, L)  # last heartbeat at t
    L.command(E.reposition(L.mav, 1, lat, lon, 270), t)  # away from home so RTL lasts
    v.advance(t + 20 + 4.9)
    assert v.mode == M.AUTO_LOITER and modes_of(v)[-1] == "AUTO.LOITER"
    hold_ev = [x for x in v.trace if x.get("reason") == "dll_hold"][0]
    assert hold_ev["t"] == pytest.approx(t + 20)
    v.advance(t + 25.1)
    assert v.mode == M.AUTO_RTL
    rtl_ev = [x for x in v.trace if x.get("reason") == "dll_action"][0]
    assert rtl_ev["t"] == pytest.approx(t + 25)  # COM_FAIL_ACT_T = 5 s
    for k in range(t + 26, t + 30):  # link returns: RTL persists
        L.heartbeat(k)
    assert v.mode == M.AUTO_RTL
    assert L.command(E.hold(L.mav, 1), t + 30) == 0 and v.mode == M.AUTO_LOITER
    v.advance(t + 40)
    assert v.mode == M.AUTO_LOITER


def test_link_recovery_during_hold_still_rtl(vl):
    v, L = vl
    t = fly_up(v, L)
    v.advance(t + 22)  # in the delayed hold
    assert v.mode == M.AUTO_LOITER
    L.heartbeat(t + 23)
    v.advance(t + 26)
    assert "AUTO.RTL" in modes_of(v)
    assert [x["t"] for x in v.trace if x.get("reason") == "dll_action"] == [pytest.approx(t + 25)]


def test_late_recovering_packet_honours_deadline_by_timestamp(vl):
    v, L = vl
    t = fly_up(v, L)
    v.advance(t + 24.0)  # the vehicle loop stalled; the next packet is stamped after the deadline
    L.heartbeat(t + 25.01)
    rtl = [x for x in v.trace if x.get("reason") == "dll_action"]
    assert rtl and rtl[0]["t"] == pytest.approx(t + 25)


def test_search_mission_trapezoidal_corners(vl):
    v, L = vl
    L.heartbeat(0)
    wps = [(0.0, 0.0), (0.0, 100.0), (60.0, 100.0)]
    items = E.search_mission([(*lla(v, e, n), 60.0) for e, n in wps], 60.0)
    assert L.upload(items, 0.0) == E.MISSION_ACCEPTED
    assert len(v.mission) == 4
    L.command(E.arm(L.mav, 1), 0.0)
    assert L.command(E.mission_start(L.mav, 1), 1.0) == 0
    assert v.mode == M.AUTO_MISSION
    speeds, t = [], 1.0
    while v.mode == M.AUTO_MISSION and t < 120:
        t += 0.02
        v.advance(t)
        if int(t * 50) % 50 == 0:
            L.heartbeat(t)
        speeds.append((round(t, 2), v.v, v.n))
    assert v.mode == M.AUTO_LOITER  # mission end → LOITER
    reached = [x["seq"] for x in v.trace if x["ev"] == "reached"]
    assert reached == [0, 1, 2, 3]
    assert any(m.get_type() == "MISSION_ITEM_REACHED" and m.seq == 3 for m in L.recv())
    # corner at (0, 100): the speed goes to 0 there (trapezoidal), peaks at cruise between
    at_corner = [s for _, s, n in speeds if abs(n - 100) < 0.06]
    assert min(at_corner) == 0.0 and max(s for _, s, _ in speeds) == pytest.approx(10.0)
    # leg 1: 100 m with a=3, v=10: 2×3.33 s ramps + 6.67 s cruise ≈ 13.3 s
    t_leg = [t for t, s, n in speeds if n > 0.01 and n < 99.9]
    assert t_leg[-1] - t_leg[0] == pytest.approx(13.3, abs=0.5)


def test_params_and_fence(vl):
    v, L = vl
    L.send(E.param_set(L.mav, 1, "COM_DL_LOSS_T", 8), 0)
    pv = [m for m in L.recv() if m.get_type() == "PARAM_VALUE"]
    assert pv and E.decode_param_value(pv[0].param_value, pv[0].param_type) == 8
    assert v.fs.dl_loss_t == 8
    L.send(E.param_request_read(L.mav, 1, "MPC_XY_CRUISE"), 0)
    pv = [m for m in L.recv() if m.get_type() == "PARAM_VALUE"]
    assert pv[0].param_value == 10.0
    fence = E.fence_items([(40.06, -88.64), (40.08, -88.64), (40.08, -88.62)])
    assert L.upload(fence, 0.0, E.MISSION_TYPE_FENCE) == 0 and len(v.fence) == 3


def test_change_speed_and_set_mode(vl):
    v, L = vl
    t = fly_up(v, L)
    assert L.command(E.change_speed(L.mav, 1, 5), t) == 0 and v.cruise == 5
    assert L.command(E.set_mode(L.mav, 1, M.AUTO_RTL), t) == 0 and v.mode == M.AUTO_RTL
    assert L.command(E.command_int(L.mav, 1, 31000), t) == E.RESULT_UNSUPPORTED


def test_malformed_command_never_kills_the_vehicle(vl, monkeypatch):
    """STK-9: NaN params are rejected, a handler that raises acks FAILED, and the vehicle keeps
    stepping and sending heartbeats."""
    v, L = vl
    v.telemetry_on = True
    L.heartbeat(0)
    nan = float("nan")
    m = L.mav.command_long_encode(L.tsys, 1, E.CMD_DO_SET_MODE, 0, 1, nan, nan, 0, 0, 0, 0)
    assert L.command(m, 0.1) == E.RESULT_DENIED
    m = L.mav.command_long_encode(L.tsys, 1, E.CMD_MISSION_START, 0, nan, 0, 0, 0, 0, 0, 0)
    assert L.command(m, 0.2) == E.RESULT_DENIED
    monkeypatch.setattr(v, "_command", lambda *a: 1 / 0)
    assert L.command(E.arm(L.mav, L.tsys), 0.3) == E.RESULT_FAILED
    L.recv()
    v.advance(2.5)
    assert any(x.get_type() == "HEARTBEAT" for x in L.recv())


@pytest.mark.parametrize("label", ["orbit_r_inf", "orbit_r_absurd", "orbit_vel_inf",
                                   "reposition_alt_inf", "reposition_alt_absurd",
                                   "reposition_speed_inf", "takeoff_alt_inf", "change_speed_inf",
                                   "param_nan", "param_inf", "mission_alt_inf"])
def test_non_finite_or_absurd_params_never_freeze_the_vehicle(vl, label):
    """R2-5: ±inf (and absurd finite values) are DENIED / refused; the position stays finite
    and telemetry keeps flowing."""
    v, L = vl
    v.telemetry_on = True
    t = fly_up(v, L)
    lat, lon = lla(v, 100, 0)
    inf, alt = math.inf, v.origin.alt_msl_m + 60
    cmds = {
        "orbit_r_inf": E.orbit(L.mav, 1, lat, lon, alt, inf),
        "orbit_r_absurd": E.orbit(L.mav, 1, lat, lon, alt, 1e12),
        "orbit_vel_inf": E.orbit(L.mav, 1, lat, lon, alt, 50, inf),
        "reposition_alt_inf": E.reposition(L.mav, 1, lat, lon, inf),
        "reposition_alt_absurd": E.reposition(L.mav, 1, lat, lon, 1e9),
        "reposition_speed_inf": E.reposition(L.mav, 1, lat, lon, alt, inf),
        "takeoff_alt_inf": E.takeoff(L.mav, L.tsys, inf),
        "change_speed_inf": E.change_speed(L.mav, 1, inf),
    }
    mode0, cruise0 = v.mode, v.cruise
    if label in cmds:
        assert L.command(cmds[label], t) == E.RESULT_DENIED
        assert (v.mode, v.cruise) == (mode0, cruise0)
    elif label.startswith("param"):
        bad = math.nan if label == "param_nan" else inf
        L.send(E.param_set(L.mav, 1, "MPC_ACC_HOR", bad), t)
        pv = [m for m in L.recv() if m.get_type() == "PARAM_VALUE"]
        assert pv and pv[0].param_value == 3.0 and v.p["MPC_ACC_HOR"] == 3.0
    else:
        item = E.MissionItem(0, E.CMD_NAV_WAYPOINT, E.FRAME_GLOBAL_INT, int(lat * 1e7),
                             int(lon * 1e7), inf)
        assert L.upload([item], t) != E.MISSION_ACCEPTED and v.mission == []
    # whatever was accepted, flying on keeps a finite position and live telemetry
    assert L.command(E.reposition(L.mav, 1, lat, lon, alt), t + 1) == 0
    L.recv()
    for k in range(t + 1, t + 10):
        L.heartbeat(k)
    assert all(math.isfinite(x) for x in (v.e, v.n, v.u, v.v))
    assert sum(m.get_type() == "GLOBAL_POSITION_INT" for m in L.recv()) >= 50
    assert not any(x["ev"] == "handler_error" for x in v.trace)


def test_non_finite_state_holds_at_last_good_position(vl):
    """R2-5 backstop: whatever made the state non-finite, the vehicle holds where it last was
    finite and keeps sending telemetry."""
    v, L = vl
    v.telemetry_on = True
    t = fly_up(v, L)
    good = (v.e, v.n, v.u)
    v._target = (math.nan, 0.0, 60.0)
    L.recv()
    for k in range(t, t + 3):
        L.heartbeat(k)
    assert (v.e, v.n, v.u) == good and v.mode == M.AUTO_LOITER
    assert any(x["ev"] == "nonfinite_state" for x in v.trace)
    assert sum(m.get_type() == "GLOBAL_POSITION_INT" for m in L.recv()) >= 20


def test_arm_denied_never_for_a_high_origin():
    """The altitude bound applies to altitude-carrying commands only (arm sends alt 0)."""
    from edith_common.geo import Origin

    v = MockVehicle(load_profile(), origin=Origin(39.74, -104.99, 1609.0), seed=1)
    L = InProcLink(v)
    L.heartbeat(0)
    assert L.command(E.arm(L.mav, L.tsys), 0) == 0
    assert L.command(E.takeoff(L.mav, L.tsys, 1609.0 + 60), 0) == 0


def test_orbit_reports_tangential_velocity_clockwise(vl):
    """STK-10: in an orbit the reported velocity is along the motion (not at the centre), and
    a positive radius orbits clockwise as in PX4."""
    v, L = vl
    v.telemetry_on = True
    t = fly_up(v, L)
    lat, lon = lla(v, 100, 0)
    assert L.command(E.orbit(L.mav, 1, lat, lon, 270, 50), t) == 0
    for k in range(t, t + 40):
        L.heartbeat(k)
    p0 = (v.e, v.n)
    L.recv()
    v.advance(t + 40.5)
    gp = [m for m in L.recv() if m.get_type() == "GLOBAL_POSITION_INT"][-1]
    p1 = (v.e, v.n)
    d = (p1[0] - p0[0], p1[1] - p0[1])
    vel = (gp.vy / 100, gp.vx / 100)  # (e, n)
    cos = (d[0] * vel[0] + d[1] * vel[1]) / (math.hypot(*d) * math.hypot(*vel))
    assert cos > 0.99, (d, vel)
    r0 = (p0[0] - 100, p0[1])
    assert r0[0] * d[1] - r0[1] * d[0] < 0      # cross < 0 ⇒ clockwise in ENU
    hdg_to_centre = math.degrees(math.atan2(100 - v.e, 0 - v.n)) % 360
    assert gp.hdg / 100 == pytest.approx(hdg_to_centre, abs=1.0)   # yaw still at the centre
    # a negative radius orbits counter-clockwise
    assert L.command(E.orbit(L.mav, 1, lat, lon, 270, -50), t + 41) == 0
    for k in range(t + 41, t + 50):
        L.heartbeat(k)
    q0 = (v.e - 100, v.n)
    v.advance(t + 50.5)
    q1 = (v.e - 100, v.n)
    assert q0[0] * q1[1] - q0[1] * q1[0] > 0


def test_udp_mock_uses_kernel_arrival_time():
    """STK-18: a datagram read late is stamped with its arrival, not its processing time."""
    import socket
    import time

    from edith_common.clock import ScaledClock
    from edith_sim.mock.udp import UdpMock

    clock = ScaledClock(time.time_ns(), 4.0)
    um = UdpMock(MockVehicle(load_profile()), clock, 0, 9)
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        t_send = um.sim_s()
        tx.sendto(b"x", um.sock.getsockname())
        time.sleep(0.2)                          # 0.8 sim s of "starvation"
        data, arrived = um.recv()
        assert data == b"x"
        if arrived is None:
            pytest.skip("no SO_TIMESTAMPNS on this platform")
        assert t_send - 0.05 <= arrived <= t_send + 0.2 < um.sim_s() - 0.5
    finally:
        tx.close()
        um.stop()
