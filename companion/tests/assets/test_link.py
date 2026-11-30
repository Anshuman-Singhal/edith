"""Link monitor timing (PLAN D3a: degraded 1.5 s, lost at COM_DL_LOSS_T, any message counts)."""

from edith_companion.assets.link import LinkMonitor


def test_states_and_countdown():
    lm = LinkMonitor(dl_loss_t=20, fail_act_t=5)
    assert lm.state(0) == "lost"  # nothing heard yet
    lm.on_message(100.0)
    assert lm.update(100.0) == ("lost", "ok")
    assert lm.state(101.49) == "ok"
    assert lm.state(101.5) == "degraded"
    assert lm.update(101.5) == ("ok", "degraded")
    assert lm.dll_countdown_s(101.5) == 23.5
    assert lm.state(119.99) == "degraded"
    assert lm.state(120.0) == "lost"
    assert lm.dll_countdown_s(124.0) == 1.0 and lm.dll_countdown_s(130.0) == 0.0
    lm.on_message(130.0)  # any inbound message is liveness
    assert lm.state(130.0) == "ok" and lm.dll_countdown_s(130.0) is None
    lm.on_message(129.0)  # out-of-order arrival never moves liveness back
    assert lm.last_heard_s == 130.0


def test_next_transition():
    lm = LinkMonitor(dl_loss_t=8, fail_act_t=5)
    lm.on_message(0.0)
    assert abs(lm.next_transition_s(1.0) - 0.5) < 1e-9
    assert abs(lm.next_transition_s(2.0) - 6.0) < 1e-9


def test_dll_countdown_is_republished_while_the_link_is_silent():
    """Dry run F1: during a jam nothing arrives, so the link loop republishes the AssetState
    about once a sim second and `dll_countdown_s` counts down (panel and HUD)."""
    import asyncio
    import time

    from edith_common.clock import ScaledClock
    from edith_companion.assets import AssetAdapter
    from edith_companion.bus import Bus
    from edith_companion.config import AssetConfig

    bus = Bus()
    clock = ScaledClock(time.time_ns(), 10.0)
    ad = AssetAdapter(AssetConfig(), clock=clock, bus=bus, dl_loss_t=20.0, fail_act_t=5.0)
    ad.has_fix, ad.tsys, ad.armed, ad.landed = True, 1, True, False
    ad.link.on_message(ad.now_s())
    seen: list[float] = []
    bus.subscribe("asset.state", lambda _t, st: st.failsafe.dll_countdown_s is not None
                  and seen.append(st.failsafe.dll_countdown_s))

    async def go():
        t = asyncio.create_task(ad._link_loop())
        await asyncio.sleep(1.2)                        # 12 sim s of silence
        t.cancel()

    asyncio.run(go())
    assert len(seen) >= 8, seen                         # ~1 per sim s from 1.5 s on
    assert seen == sorted(seen, reverse=True) and seen[0] - seen[-1] >= 8


def test_adapter_loops_are_supervised(monkeypatch):
    """RUN-1: one exception in the heartbeat or link loop restarts it (task.error), never kills
    the asset's link monitoring."""
    import asyncio
    import time

    from edith_common.clock import ScaledClock
    from edith_companion.assets import AssetAdapter
    from edith_companion.bus import Bus
    from edith_companion.config import AssetConfig

    bus = Bus()
    errors = []
    bus.subscribe("task.error", lambda _t, m: errors.append(m["task"]))
    ad = AssetAdapter(AssetConfig(mav_port=0), clock=ScaledClock(time.time_ns(), 1.0), bus=bus)
    n = {"link": 0}
    orig = ad.link.update

    def flaky(t):
        n["link"] += 1
        if n["link"] == 1:
            raise ValueError("bad link sample")
        return orig(t)

    ad.link.update = flaky

    async def go():
        await ad.connect(timeout_s=None)
        await asyncio.sleep(0.9)
        alive = [not t.done() for t in ad._bg]
        await ad.close()
        return alive

    alive = asyncio.run(go())
    assert all(alive) and "drone1.link" in errors and n["link"] > 2
