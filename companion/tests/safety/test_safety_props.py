"""D3b: Hypothesis properties for I1–I5 and I7 (≥1,000 examples each).

Random operator/glasses/world event sequences drive SafetyCore with a recording FakeAdapter.
Each property is checked twice: by an oracle written here over the raw FakeAdapter record and the
core state, and by the runtime InvariantMonitor (which must report no violation).
"""

from __future__ import annotations

from _c_safety import LIVE, Harness
from edith_companion.safety.core import LIVE_STATES, TRANSITIONS
from edith_companion.safety.testing import make_teammate
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

ASSETS = ["drone1", "drone2"]
VERBS = ["goto", "orbit", "search", "rtl", "land", "follow"]
TEXTS = ["confirm", "Confirm.", "confirmed", "cancel", "say again", "dismiss", "conform"]

ctx_s = st.sampled_from(["live", "none", "stale"])
press_s = st.tuples(st.just("press"), st.sampled_from(TEXTS), ctx_s,
                    st.sampled_from(["ptt", "bt_ptt", "text"]),
                    st.sampled_from([0, 300, 900]), st.sampled_from([0, 500, 2000, 9000]),
                    st.sampled_from([0, 0, 1000, 2000]))
action_s = st.one_of(
    st.tuples(st.just("command"), st.sampled_from(ASSETS), st.sampled_from(VERBS), ctx_s),
    st.tuples(st.just("happy"), st.sampled_from(ASSETS), st.sampled_from(VERBS)),
    st.tuples(st.just("card_shown"), st.booleans()),
    st.tuples(st.just("advance"), st.sampled_from([50, 300, 700, 1500, 6000, 11000])),
    press_s,
    st.tuples(st.just("two_finger"), st.sampled_from([900, 1000, 1500]), ctx_s),
    st.tuples(st.just("tap"), st.sampled_from(["tap", "double_tap", "triple_tap"]),
              st.integers(0, 3)),
    st.tuples(st.just("stop"), st.sampled_from(["all", "drone1", "drone2"])),
    st.tuples(st.just("link"), st.sampled_from(ASSETS), st.sampled_from(["ok", "lost"])),
    st.tuples(st.just("ground"), st.sampled_from(ASSETS), st.booleans()),
    st.tuples(st.just("disconnect"), st.booleans()),
    st.tuples(st.just("warning"), st.just(0)),
    st.tuples(st.just("card_cleared"), st.just(0)),
    st.tuples(st.just("touch"), st.sampled_from([800, 1200])),
    # adversarial presses aimed at single rules: started in lockout but received after it
    # (rule 3), released after expiry (rule 5), multi-line lure (rule 6)
    st.tuples(st.just("lure"), st.sampled_from(["lockout", "late", "multiline"])),
    # a stop while a composed takeoff is climbing, then the vehicles reach altitude
    st.tuples(st.just("stop_climb"), st.sampled_from(["all", "drone1", "drone2"])),
)
scenario_s = st.tuples(st.booleans(), st.tuples(st.booleans(), st.booleans()),
                       st.lists(action_s, min_size=1, max_size=30))

SETTINGS = settings(max_examples=1000, deadline=None, derandomize=True,
                    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])


def _ctx(h, c):
    return LIVE if c == "live" else (None if c == "none" else "prop-stale")


def run(scn):
    instant, landed, actions = scn
    h = Harness(temple_enabled=True, instant=instant, landed=landed)
    h.world.teammates["tm-2"] = make_teammate("tm-2", ts_ms=h.clock.t + 10**9)
    h.adapter.authorize = None             # record everything the core asks for (no filtering)
    trace = []                             # (live_count, state dict) after every action
    for a in actions:
        k = a[0]
        if k == "command":
            h.command(a[1], a[2], ctx=_ctx(h, a[3]), follow_uid="tm-2")
        elif k == "happy":
            if h.live is None:
                h.command(a[1], a[2], ctx=None, follow_uid="tm-2")
            if h.live is not None:
                if h.live.f.get("card_shown_ms") is None:
                    h.card_shown()
                h.advance(1000)
                h.confirm()
        elif k == "card_shown":
            if a[1] and h.live is not None:
                h.card_shown()
            else:
                h.card_shown("prop-stale")
        elif k == "advance":
            h.advance(a[1])
        elif k == "press":
            _, text, c, method, held, hold, final = a
            h.press(text, verb={"cancel": "cancel", "say again": "say_again",
                                "dismiss": "dismiss"}.get(text, "confirm"),
                    ctx=_ctx(h, c), method=method, held_ms=held, hold_ms=hold, final_ms=final)
        elif k == "two_finger":
            h.two_finger(a[1], ctx=_ctx(h, a[2]))
        elif k == "tap":
            h.tap(a[1], a[2])
        elif k == "stop":
            h.core.stop(a[1], "companion")
        elif k == "link":
            h.world.update_asset(a[1], link=a[2])
        elif k == "ground":
            h.world.update_asset(a[1], landed=a[2], armed=not a[2],
                                 alt_agl_m=0.0 if a[2] else 60.0)
        elif k == "disconnect":
            h.core.on_glasses_disconnect()
            if a[1]:
                h.core.on_glasses_connect()
        elif k == "warning":
            h.core.on_warning("al-W")
        elif k == "card_cleared":
            if h.live is not None:
                h.hud("card_cleared", h.live.id)
        elif k == "lure" and h.live is not None:
            if h.live.f.get("card_shown_ms") is None:
                h.card_shown()
            if a[1] == "lockout":
                h.advance(700)
                h.confirm(held_ms=300)
            elif a[1] == "late":
                h.confirm(hold_ms=10_500)
            else:
                h.press("Confirm.", lines=["and then you confirm it.", "Confirm."])
        elif k == "stop_climb":
            h.core.stop(a[1], "temple")
            for aid in ASSETS:
                h.world.update_asset(aid, landed=False, armed=True, alt_agl_m=60.0)
            h.advance(100)
        elif k == "touch":
            p = h.live
            if p is not None:
                h.core.on_touch_companion(p.id, p.f["nonce"], h.clock.t - a[1], h.clock.t)
        trace.append((sum(p.state in LIVE_STATES for p in h.core.proposals.values()), k))
    return h, trace


def _conf_index(h):
    """log index of each Confirmation, of each stop (per asset), of each disconnect."""
    conf, stops, disc = {}, [], []
    for i, (k, p) in enumerate(h.log):
        if k == "confirmation":
            conf[p.proposal_id] = (i, p)
        elif k == "safety_stop":
            stops.append((i, p))
        elif k == "glasses" and p["state"] == "disconnected":
            disc.append(i)
    return conf, stops, disc


@SETTINGS
@given(scenario_s)
def test_I1_motion_only_from_dispatched_validly_confirmed(actions):
    h, _ = run(actions)
    conf, _, _ = _conf_index(h)
    for c in h.adapter.motion():
        pid = c["proposal_id"]
        p = h.core.proposals.get(pid)
        assert p is not None and p.state == "dispatched" and p.f["asset_id"] == c["asset_id"]
        assert pid in conf
        cf = conf[pid][1]
        cs = p.f["card_shown_ms"]
        assert cs is not None and cf.press.est_start_ms >= cs + 600
        assert cf.ts_ms <= p.f["expires_ms"] + 1500
        if cf.method in ("ptt", "bt_ptt", "text"):
            assert cf.asr.text_norm == "confirm"
        if cf.method == "two_finger_hold":
            assert cf.duration_ms >= 1000
    assert not [v for v in h.monitor.violations if v[0] == "I1"]


@SETTINGS
@given(scenario_s)
def test_I2_unconfirmed_outbound_only_safe_or_config(actions):
    h, _ = run(actions)
    for c in h.adapter.calls:
        if c["cls"] == "INTERNAL":
            continue
        assert c["cls"] in ("MOTION", "SAFE", "CONFIG")
        p = h.core.proposals.get(c["proposal_id"]) if c["proposal_id"] else None
        if p is None or p.confirmation is None:
            assert c["cls"] in ("SAFE", "CONFIG") and c["op"] == "hold"
    assert not [v for v in h.monitor.violations if v[0] == "I2"]


@SETTINGS
@given(scenario_s)
def test_I3_at_most_one_live_proposal(actions):
    h, trace = run(actions)
    assert all(n <= 1 for n, _ in trace)
    live = [k for k, p in h.log if k == "proposal.transition"]
    assert live is not None
    assert not [v for v in h.monitor.violations if v[0] == "I3"]


@SETTINGS
@given(scenario_s)
def test_I4_no_command_survives_glasses_disconnect(actions):
    h, _ = run(actions)
    conf, _, disc = _conf_index(h)
    created = {}
    for i, (k, p) in enumerate(h.log):
        if k == "proposal.transition" and p["from"] is None:
            created[p["proposal_id"]] = i
        if k == "glasses" and p["state"] == "disconnected":
            # the card was invalidated before the disconnect was announced
            assert all(q.state not in LIVE_STATES or created.get(q.id, 1 << 60) > i
                       for q in h.core.proposals.values())
    for pid, (ci, _) in conf.items():
        assert not any(created[pid] < d < ci for d in disc)
    assert not [v for v in h.monitor.violations if v[0] == "I4"]


@SETTINGS
@given(scenario_s)
def test_I5_every_transition_in_event_log(actions):
    h, _ = run(actions)
    replay: dict[str, str | None] = {}
    for k, p in h.log:
        if k == "proposal.transition":
            pid = p["proposal_id"]
            assert replay.get(pid) == p["from"]
            assert p["from"] is None or p["to"] in TRANSITIONS[p["from"]]
            replay[pid] = p["to"]
    assert replay == {pid: q.state for pid, q in h.core.proposals.items()}
    snaps = {}
    for k, p in h.log:
        if k == "proposal":
            snaps[p.proposal_id] = p.state
    assert snaps == replay
    assert not [v for v in h.monitor.violations if v[0] == "I5"]


@SETTINGS
@given(scenario_s)
def test_I7_no_motion_after_stop_unless_confirmed_later(actions):
    h, _ = run(actions)
    conf, stops, _ = _conf_index(h)
    call_idx = {}
    j = 0
    for i, (k, _p) in enumerate(h.log):         # map each outbound record to its log index
        if k == "outbound":
            call_idx[j] = i
            j += 1
    outbound_calls = [c for c in h.adapter.calls if c["cls"] != "INTERNAL"]
    for n, c in enumerate(outbound_calls):
        if c["cls"] != "MOTION":
            continue
        li = call_idx[n]
        ci = conf[c["proposal_id"]][0]
        for si, s in stops:
            scoped = s.scope == "all" or s.scope == c["asset_id"]
            if scoped and si < li:
                assert ci > si, f"{c['op']} to {c['asset_id']} after stop from older confirm"
    # stop() cancels repeating tasks before the hold
    for i, c in enumerate(h.adapter.calls):
        if c["op"] == "hold":
            assert any(d["op"] == "cancel_tasks" and d["asset_id"] == c["asset_id"]
                       for d in h.adapter.calls[:i])
    assert not [v for v in h.monitor.violations if v[0] == "I7"]


def test_scenarios_exercise_dispatch_and_stops():
    """Guard against vacuous properties: the strategy reaches dispatch, stops and follow loops."""
    from hypothesis import find

    find(scenario_s, lambda a: (lambda h: len(h.adapter.motion()) >= 2
                                and any(c["op"] == "hold" for c in h.adapter.calls))(run(a)[0]),
         settings=settings(max_examples=2000, deadline=None, database=None))
    find(scenario_s, lambda a: any(c["op"] == "follow_reissue"
                                   for c in run(a)[0].adapter.calls),
         settings=settings(max_examples=2000, deadline=None, database=None))
