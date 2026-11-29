"""TAK link integration (D5): mesh-emu partition through the real linkshaper (D2), TCP missed
pongs, multicast loopback. All assertions about delivery are on the fake router's log."""

from __future__ import annotations

import asyncio
import logging
import os
import random
import time

import pytest
from _tak_helpers import make_track
from edith_common.clock import ScaledClock
from edith_common.models import Feedback
from edith_companion.tak import TakConfig, TakService, cot
from edith_companion.tak import events as E
from edith_companion.tak.transports import MeshTransport

pytestmark = pytest.mark.integration
SPEED = 2.0   # wall margins: 1 sim-s = 0.5 wall-s
log = logging.getLogger(__name__)


@pytest.fixture
def base(monkeypatch):
    b = random.randrange(2000, 40000, 50) + (os.getpid() % 50)
    monkeypatch.setenv("EDITH_PORT_BASE", str(b))
    return b


def _clock():
    return ScaledClock(time.time_ns(), SPEED)


async def _until(pred, clock, timeout_s, step_s=0.05):
    end = clock.now_ms() + timeout_s * 1000
    while clock.now_ms() < end:
        if pred():
            return True
        await clock.asleep(step_s)
    return pred()


def _fb(tid, verb, clock):
    return Feedback(track_id=tid, verb=verb, operator_id="op", method="voice", alert_id="a",
                    ts_ms=clock.now_ms())


def test_mesh_emu_partition_25s(base, tmp_path):
    from edith_sim.linkshaper.relay import Relay
    from edith_sim.linkshaper.shaper import Shaper, Window
    from edith_sim.teammates import TeammateSim
    from edith_tools.cot_router import CotRouter, read_log

    async def main():
        clock = _clock()
        router = CotRouter(tmp_path / "router.jsonl", clock, base=base, tcp=False)
        await router.start()
        shaper = Shaper()
        relay = Relay(shaper, clock, {}, tak=True, base=base)
        relay.start()
        tms = TeammateSim({"teammates": [{"callsign": "VIKING 1-2", "path": [
            {"t": 0, "e": -120, "n": 40}, {"t": 360, "e": -60, "n": 100}]}]}, clock)
        await tms.start()
        tm_task = asyncio.create_task(tms.run())
        svc = TakService(TakConfig(transport="mesh-emu"), clock)
        changes = []
        svc.on_link_state(lambda s, t: changes.append((s, t)))
        await svc.start()
        try:
            svc.update_self(40.0699, -88.6302, 210.0)
            assert await _until(lambda: svc.link_state == "ok", clock, 4)
            for tid, cls, e in (("A", "person", 100), ("B", "vehicle", 300), ("C", "person", -200),
                                ("D", "person", 400)):
                svc.publish_track(make_track(tid, cls, e, 200))
            await clock.asleep(1.5)
            # start the window mid-way between inbound packets, then put one event in flight
            assert await _until(lambda: 300 <= clock.now_ms() - svc.monitor.last_inbound_ms <= 600,
                                clock, 3, 0.02)
            svc.publish_track(make_track("A", "person", 101, 200))
            t_pre = svc._live[cot.track_uid("companion-01", "A")].time_ms
            li = svc.monitor.last_inbound_ms
            t_part = clock.now_ms()
            shaper.add(Window("tak:*", relay.sim_s(), relay.sim_s() + 25.0))
            t_end = t_part + 25_000
            a_times = []
            for k in range(12):                     # A moves every 2 s through the window
                assert await _until(lambda k=k: clock.now_ms() >= t_part + 2000 * (k + 1), clock, 3)
                svc.publish_track(make_track("A", "person", 102 + k, 200))
                a_times.append(svc._live[cot.track_uid("companion-01", "A")].time_ms)
                if k == 0:
                    svc.publish_spi("D1", 40.0705, -88.63)
                elif k == 1:
                    svc.clear_spi("D1")             # its last SPI (10 s stale) expires unsent
                    svc.on_feedback(_fb("B", "mark", clock))
                elif k == 2:
                    svc.track_lost("B")             # MARKed → one LKP
                elif k == 3:
                    svc.track_lost("C")             # unmarked → delete
                elif k == 4:
                    svc.on_feedback(_fb("D", "dismiss", clock))
            enq = svc.outbox.stats["enqueued"]
            assert await _until(lambda: clock.now_ms() >= t_end, clock, 5)
            assert await _until(lambda: svc.link_state == "ok", clock, 4)
            # the flush ends with A's latest live state (also queued): wait for both copies
            a_last = cot.fmt_time(a_times[-1])
            assert await _until(lambda: sum(r.get("uid") == cot.track_uid("companion-01", "A")
                                            and r.get("time") == a_last
                                            for r in router.records) >= 2, clock, 3)
            # the relay is a router peer now, so the next 2 s teammate PLI is fanned out to us
            assert await _until(lambda: "EDITH-SIM-tm-2" in svc.teammates, clock, 3)
            return svc, changes, t_part, li, t_end, t_pre, a_times, enq, read_log(
                tmp_path / "router.jsonl")
        finally:
            tm_task.cancel()
            await svc.stop()
            tms.close()
            relay.stop()
            await router.stop()

    svc, changes, t_part, li, t_end, t_pre, a_times, enq, recs = asyncio.run(main())
    lost = [t for s, t in changes if s == "lost" and t > t_part]
    ok = [t for s, t in changes if s == "ok" and t > t_part]
    # 3 s of silence from the last packet heard before the window (+ one 100 ms tick, jitter)
    assert lost and lost[0] - li <= 3000 + 250, (changes, li)
    assert ok and ok[0] - t_end <= 2000, (changes, t_end)
    assert enq >= 5, enq                                      # counted before compaction
    u = {k: cot.track_uid("companion-01", k) for k in "ABCD"}
    after = [r for r in recs if r["t_ms"] >= ok[0] - 50 and r["type"] != "t-x-c-t"
             and (r.get("uid") or "").startswith("EDITH-companion-01-")]
    during = [r for r in recs if t_part + 500 < r["t_ms"] < t_end - 500]
    assert not [r for r in during if (r.get("uid") or "").startswith("EDITH-companion-01")], \
        "partition leaked"
    flushed = [r for r in after if cot.parse_time(r["time"]) < ok[0] - 50]
    assert len(flushed) >= 5
    # lookback: the event in flight when the window opened is re-sent
    assert any(r["uid"] == u["A"] and cot.parse_time(r["time"]) == t_pre for r in flushed)
    # every queued A update arrives with its original time, in order (first arrivals)
    seen, first = set(), []
    for r in flushed:
        key = (r["uid"], r["time"])
        if key not in seen:
            seen.add(key)
            first.append(r)
    got_a = [cot.parse_time(r["time"]) for r in first if r["uid"] == u["A"]
             and cot.parse_time(r["time"]) > t_part]
    assert got_a == a_times, (got_a, a_times)
    part = [cot.parse_time(r["time"]) for r in first if cot.parse_time(r["time"]) >= t_part]
    assert part == sorted(part), "queue not flushed in order"
    # expired events dropped
    assert not [r for r in after if r["type"] == "b-m-p-s-p-i"]
    # retractions: C and D deleted, B never deleted, B's LKP re-sent (lookback/queue + live set)
    dels = {r["uid"] for r in after if r["type"] == "t-x-d-d"}
    assert {u["C"], u["D"]} <= dels and u["B"] not in {r["uid"] for r in recs
                                                         if r["type"] == "t-x-d-d"}
    b_last = [r for r in after if r["uid"] == u["B"]][-1]
    assert b_last["how"] == "h-e" and b_last["remarks"].startswith("EXERCISE LKP ")
    # latest live-track states re-sent last
    a_last = [r for r in after if r["uid"] == u["A"]][-1]
    assert cot.parse_time(a_last["time"]) == a_times[-1]
    # PLI compacted: at most one queued self PLI during the window
    self_q = {r["time"] for r in flushed if r["uid"] == "EDITH-companion-01-self"
              and t_part <= cot.parse_time(r["time"])}
    assert len(self_q) <= 1
    assert svc.outbox.stats["dropped_expired"] >= 1
    assert svc.teammates["EDITH-SIM-tm-2"].source == "sim"


def test_tcp_stop_answering_pings_two_misses_lost(base, tmp_path):
    from edith_tools.cot_router import CotRouter

    async def main():
        clock = _clock()
        router = CotRouter(tmp_path / "r.jsonl", clock, base=base)
        await router.start()
        svc = TakService(TakConfig(transport="tcp"), clock)
        await svc.start()
        try:
            assert await _until(lambda: svc.link_state == "ok", clock, 5)
            svc.publish_track(make_track("1"))
            await clock.asleep(0.5)
            assert any(r["uid"].endswith("trk-1") for r in router.records)
            router.answer_pings = False
            t_off = clock.now_ms()
            assert await _until(lambda: svc.link_state == "lost", clock, 10)
            t_lost = svc.monitor.changed_ms
            misses = svc.monitor.misses
            router.answer_pings = True
            assert await _until(lambda: svc.link_state == "ok", clock, 5)
            return t_off, t_lost, misses
        finally:
            await svc.stop()
            await router.stop()

    t_off, t_lost, misses = asyncio.run(main())
    assert misses == 2
    assert 3000 <= t_lost - t_off <= 9500   # ping every 3 s; the 2nd missed pong → lost


def test_multicast_loopback(base):
    async def main():
        clock = _clock()
        rx = TakService(TakConfig(transport="mesh", companion_id="rx"), clock)
        try:
            await rx.start()
            tx = MeshTransport()
            await tx.start(lambda d: None)
        except OSError as e:
            return f"multicast unavailable: {e}"
        try:
            ev = E.build_teammate(4, clock.now_ms(), 40.07, -88.63, 177.0, callsign="VIKING 1-4")
            for _ in range(5):
                tx.send(cot.to_xml(ev).encode())
                if await _until(lambda: "EDITH-SIM-tm-4" in rx.teammates, clock, 1.0):
                    break
            if "EDITH-SIM-tm-4" not in rx.teammates:
                return "no multicast loopback delivery on this host"
            assert rx.link_state == "ok"
            return None
        finally:
            await tx.stop()
            await rx.stop()

    reason = asyncio.run(main())
    if reason:
        log.warning("multicast loopback test skipped: %s", reason)
        pytest.skip(reason)
