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
