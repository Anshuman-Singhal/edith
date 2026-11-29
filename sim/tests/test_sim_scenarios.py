import hashlib
import json
from pathlib import Path

import pytest
from edith_common.px4 import encode as E
from edith_sim.linkshaper import jam_windows
from edith_sim.mock import InProcLink, MockVehicle
from edith_sim.mover import Mover
from edith_sim.profile import load_profile
from edith_sim.runner import AlertJoin, ScenarioRunner
from edith_sim.scenario.lint import Linter, lint_file
from edith_sim.scenario.model import load_scenario, load_yaml

ROOT = Path(__file__).resolve().parents[2]
SCEN = ROOT / "scenarios"
VIGNETTE = SCEN / "demo_vignette.yaml"


@pytest.fixture(scope="module")
def vignette_lint():
    lin = Linter(load_scenario(VIGNETTE), str(VIGNETTE))
    return lin, lin.run()


def test_yaml_on_is_a_string_key():
    assert load_yaml("on: {event: x}\nvideo: off\nok: true") == {
        "on": {"event": "x"}, "video": "off", "ok": True}


@pytest.mark.parametrize("path", sorted(SCEN.glob("*.yaml")), ids=lambda p: p.name)
def test_every_scenario_lints(path):
    rep = lint_file(str(path), beats=path.name == "demo_live.yaml")
    assert rep.ok, "\n".join(rep.lines())


def test_vignette_reproduces_sim7_bounds(vignette_lint):
    _, rep = vignette_lint
    lb = {r.idx: r.lb for r in rep.rows}
    expected = {0: 5.2, 1: 24.2, 2: 24.2, 3: 12.0, 6: 1.2, 10: 1.2, 12: 3.0, 13: 20.0,
                14: 25.0, 16: 1.2, 17: 1.2}
    for i, v in expected.items():
        assert lb[i] == pytest.approx(v, abs=0.05), (i, rep.rows[i])
    assert lb[15] == 0.0


def test_vignette_kinematics(vignette_lint):
    lin, _ = vignette_lint
    r = lin.r
    d1 = [(x["t"], x["mode"]) for x in r.traces["drone1"] if x["ev"] == "mode"]
    d2 = [(x["t"], x["mode"], x["reason"]) for x in r.traces["drone2"] if x["ev"] == "mode"]
    assert d1[0][1] == "AUTO.MISSION" and d1[1][1] == "AUTO.LOITER" and 260 <= d1[1][0] <= 290
    assert ("POSCTL.ORBIT" in [m for _, m, _ in d2])
    hold = next(t for t, m, why in d2 if why == "dll_hold")
    rtl = next(t for t, m, why in d2 if why == "dll_action")
    assert rtl - hold == pytest.approx(5.0) and 318 <= hold <= 321
    stop = next(t for t, m, why in d2 if why == "cmd" and m == "AUTO.LOITER")
    assert stop == pytest.approx(351.2)
    assert r.alert_t["veh-7"] < 280 and "deer-1" in r.alert_t


def test_infeasible_copy_fails_naming_the_expect():
    rep = lint_file(str(SCEN / "tests" / "infeasible_vignette.yaml"))
    assert not rep.ok
    bad = [r for r in rep.rows if not r.ok]
    assert [r.idx for r in bad] == [2]
    assert "expect[2] after ovw" in "\n".join(rep.lines())


def test_lint_rule3_and_rule2(tmp_path):
    sc = load_yaml(VIGNETTE.read_text())
    sc["events"][1]["on"] = {"card_shown": "nope"}
    sc["events"].append({"id": "x", "t": 5, "say": "drone two orbit nai two"})
    sc["expect"].append({"after": "scout", "by_t": 10, "proposal": {"state": "dispatched"}})
    sc["expect"].append({"after": {"gt": "entity_in_fov", "asset": "drone2", "entity": "deer-1",
                                   "min_dwell_s": 300}, "within_s": 5, "alert": {}})
    p = tmp_path / "bad.yaml"
    p.write_text(json.dumps(sc))
    rep = lint_file(str(p))
    txt = "\n".join(rep.lines())
    assert "unknown event 'nope'" in txt and "lacks cmd" in txt and "by_t" in txt
    assert "GT anchor never occurs" in txt


def test_beats_outside_window_fail(tmp_path):
    sc = load_yaml((SCEN / "demo_live.yaml").read_text())
    for b in sc["beats"]:
        if b["id"] == "jam_lost":
            b["window"]["to_s"] = 7
    p = tmp_path / "live.yaml"
    p.write_text(json.dumps(sc))
    rep = lint_file(str(p), beats=True)
    assert not rep.ok and any("jam_lost" in r.label and not r.ok for r in rep.beats)


def _mock_trace(seed: int) -> str:
    v = MockVehicle(load_profile(), 0, seed=seed, telemetry=True)
    L = InProcLink(v)
    L.heartbeat(0)
    L.command(E.arm(L.mav, 1), 0.5)
    L.command(E.takeoff(L.mav, 1, 270), 1.0)
    for k in range(2, 30):
        L.heartbeat(k)
        L.recv()
    L.command(E.rtl(L.mav, 1), 30)
    v.advance(80)  # silence → no DLL while in RTL already; then landing
    return v.trace_sha256()


def _det_hash(seed: int) -> str:
    sc = load_scenario(VIGNETTE)
    sc.seed = seed
    jam = [w.__dict__ for e in sc.events if e.jam for w in jam_windows(e.t, e.jam.duration_s,
                                                                         e.jam.links)]
    h = hashlib.sha256()
    h.update(Mover(sc).sha256().encode())
    h.update(json.dumps(jam, sort_keys=True).encode())
    h.update(_mock_trace(seed).encode())
    return h.hexdigest()


def test_same_seed_identical_sha256():
    assert _det_hash(7) == _det_hash(7)
    sc = load_scenario(VIGNETTE)
    assert Mover(sc, 7).sha256() != Mover(sc, 8).sha256()  # the deer loiter phase is seeded


class StubGlasses:
    def __init__(self):
        self.said, self.touched, self._card, self._alert = [], [], None, None

    def say(self, text):
        self.said.append(text)

    def touch(self, kind, duration_ms=None):
        self.touched.append(kind)

    def on_card_shown(self, cb):
        self._card = cb

    def on_alert_shown(self, cb):
        self._alert = cb


class StubLinks:
    def __init__(self):
        self.jams = []

    def jam(self, t_s, duration_s, links):
        self.jams.append((t_s, duration_s, links))


def test_runner_seams(tmp_path):
    sc = load_scenario(VIGNETTE)
    ev, dets = tmp_path / "eventlog.jsonl", tmp_path / "gt_dets_0.jsonl"
    dets.write_text("".join(json.dumps({"det_id": f"d{i}", "entity_id": "deer-1"}) + "\n"
                            for i in range(3)))
    ev.write_text(json.dumps({"type": "alert.created", "body": {"alert_id": "a1",
                                                               "track_id": "t1"}}) + "\n"
                  + '{"type": "track.update", "body": {"track_id": "t1"')  # partial line
    g, links = StubGlasses(), StubLinks()
    run = ScenarioRunner(sc, g, links, AlertJoin(ev, [dets]))
    run.tick(30)
    assert g.said == ["drone one scout nai one"]
    g._card("prop-1")
    run.tick(31.9)
    assert g.said[-1] != "confirm"
    run.tick(32.0)
    assert g.said[-1] == "confirm"
    g._alert("a1")  # track.update not complete yet → re-polled later
    run.tick(80)
    assert "dismiss" not in g.said
    with ev.open("a") as fh:
        fh.write(', "det_ids": ["d0", "d1", "d2"]}}\n')
    run.tick(81)
    run.tick(84.1)
    assert g.said[-1] == "dismiss"
    run.tick(300)
    assert links.jams == [(300, 25.0, ["mavlink:drone2", "tak:*"])]
    run.tick(350)
    assert g.touched == ["triple_tap"]


def test_runner_gt_anchor_and_live_mode():
    sc = load_scenario(SCEN / "demo_live.yaml")
    g, links = StubGlasses(), StubLinks()
    run = ScenarioRunner(sc, g, links, headless=False)
    run.tick(10)
    assert g.said == []  # live: the operator speaks, the runner does not
    run.on_gt("asset_mode", asset="drone2", mode="POSCTL.ORBIT")
    run.tick(170)
    assert links.jams and links.jams[0][1] == 25.0


def _rec(kind, **body):
    return json.dumps({"kind": kind, **body}) + "\n"


def test_alert_join_is_incremental_and_drops_unresolvable(tmp_path, monkeypatch):
    """STK-8: non-track alerts and false-alarm tracks are dropped after one poll; unchanged
    files are not re-read; a re-shown banner is not queued twice."""
    from pathlib import Path

    sc = load_scenario(VIGNETTE)
    ev, dets = tmp_path / "events.jsonl", tmp_path / "gt_dets_0.jsonl"
    dets.write_text(json.dumps({"det_id": "f1", "entity_id": None}) + "\n")
    ev.write_text(_rec("alert.created", alert_id="link1")
                  + _rec("alert.created", alert_id="fa1", track_id="t9")
                  + _rec("track.update", track_id="t9", det_ids=["f1"]))
    opens = []
    real_open = Path.open

    def counting_open(self, *a, **kw):
        opens.append(self.name)
        return real_open(self, *a, **kw)

    monkeypatch.setattr(Path, "open", counting_open)
    g = StubGlasses()
    run = ScenarioRunner(sc, g, StubLinks(), AlertJoin(ev, [dets]))
    for aid in ("link1", "fa1", "link1", "fa1"):
        g._alert(aid)
    for k in range(1000):
        run.tick(k / 100)
    assert run._pending_alerts == []
    assert len(opens) <= 4, opens


def test_cards_map_to_the_tasking_that_asked_for_them(tmp_path):
    """STK-14: if one tasking `say` never produces a card, the next card is attributed to the
    tasking whose asset/steps it carries, not to the oldest one."""
    sc = load_scenario(VIGNETTE)
    ev = tmp_path / "events.jsonl"
    ev.write_text("")
    g = StubGlasses()
    run = ScenarioRunner(sc, g, StubLinks(), AlertJoin(ev, []))
    tasking = [e for e in sc.events if e.cmd is not None and e.say is not None][:2]
    for e in tasking:
        run._fire(e, 30.0)
    second = tasking[1].cmd
    with ev.open("a") as f:
        f.write(_rec("safety.proposal", proposal_id="p2", asset_id=second.asset,
                     steps=[{"verb": v, "params": {}} for v in second.steps]))
    g._card("p2")
    assert run._card_event == {"p2": tasking[1].id}


def test_lint_rejects_dup_ids_unknown_on_keys_and_dead_events(tmp_path):
    """STK-13: typo'd triggers and duplicate ids are lint errors, not silent no-ops."""
    sc = load_yaml(VIGNETTE.read_text())
    sc["events"].append({"id": "typo", "on": {"card_show": "scout"}, "say": "confirm"})
    sc["events"].append({"id": "typo2", "on": {"gt": "asset_mod", "asset": "drone1"},
                         "say": "status"})
    sc["events"].append(dict(sc["events"][0]))
    p = tmp_path / "bad.yaml"
    p.write_text(json.dumps(sc))
    txt = "\n".join(lint_file(str(p)).lines())
    assert "unknown on keys ['card_show']" in txt and "unknown gt kind 'asset_mod'" in txt
    assert "event scout: duplicate id" in txt
    sc["events"] = sc["events"][:-3] + [{"id": "dead", "on": {"event": "orb2_ok"},
                                         "say": "confirm"},
                                        {"id": "orb2_ok", "on": {"card_shown": "nope2"},
                                         "say": "confirm"}]
    p.write_text(json.dumps(sc))
    txt = "\n".join(lint_file(str(p)).lines())
    assert "event dead: never fires in the pre-run" in txt


def test_prerun_drops_commands_inside_a_mavlink_jam(tmp_path):
    """STK-11: a dispatch inside a `mavlink:` jam never reaches the vehicle in the pre-run
    (the real link drops it too), so an expect that needs it fails lint."""
    sc = load_yaml(VIGNETTE.read_text())
    sc["events"] = [
        {"id": "jam", "t": 10, "jam": {"duration_s": 60, "links": ["mavlink:drone2"]}},
        {"id": "ovw", "t": 20, "say": "drone two overwatch my position radius one five zero",
         "cmd": {"asset": "drone2", "steps": ["takeoff", "observe"], "target": {"self": True},
                 "radius_m": 150}},
        {"id": "ovw_ok", "on": {"card_shown": "ovw"}, "after_s": 2, "say": "confirm"}]
    sc["expect"] = [{"after": "ovw", "within_s": 35, "gt": {"asset": "drone2",
                                                            "mode": "POSCTL.ORBIT"}}]
    sc["beats"] = []
    p = tmp_path / "jammed.yaml"
    p.write_text(json.dumps(sc))
    rep = lint_file(str(p))
    assert not rep.ok and "predicate never holds" in "\n".join(rep.lines())
