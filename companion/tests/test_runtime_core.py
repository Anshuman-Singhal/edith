"""Bus, eventlog (tolerant reader, join records), world projection, config."""

from __future__ import annotations

import asyncio
import json

from edith_common.models import HudState
from edith_companion.bus import Bus, matches
from edith_companion.config import CompanionConfig
from edith_companion.eventlog import EventLog, EventTail, read_events, track_det_ids
from edith_companion.world import MinimalHudProjector, World


def test_bus_patterns_and_async_handlers():
    assert matches("asset.*", "asset.state") and matches("*", "x") and not matches("a.*", "ab")
    bus, got = Bus(), []

    async def ah(t, m):
        got.append(("async", t))

    async def go():
        bus.subscribe("asset.*", lambda t, m: got.append((t, m)))
        bus.subscribe("asset.state", ah)
        bus.subscribe("asset.state", lambda t, m: 1 / 0)  # never breaks the publisher
        q = bus.queue("hud.*")
        bus.publish("asset.state", 1)
        bus.publish("hud.dirty", 2)
        await bus.drain()
        assert q.get_nowait() == ("hud.dirty", 2)

    asyncio.run(go())
    assert got == [("asset.state", 1), ("async", "asset.state")]


def test_eventlog_join_records_and_partial_line(tmp_path):
    log = EventLog(tmp_path)
    log.alert_created("al-1", "trk-3", tier="caution")
    log.track_update("trk-3", ["d1", "d2"])
    log.track_update("trk-3", ["d2", "d9"])
    log.close()
    with (tmp_path / "events.jsonl").open("a") as f:
        f.write('{"t_ms": 1, "kind": "track.upd')  # writer mid-line
    recs = read_events(tmp_path)
    assert [r["kind"] for r in recs] == ["alert.created", "track.update", "track.update"]
    assert recs[0]["alert_id"] == "al-1" and recs[0]["track_id"] == "trk-3"
    assert track_det_ids(recs) == {"trk-3": ["d1", "d2", "d9"]}
    # WS-D's AlertJoin reads `kind` + body-or-record
    tail = EventTail(tmp_path)
    assert len(tail.poll()) == 3
    with (tmp_path / "events.jsonl").open("a") as f:
        f.write('ate", "track_id": "trk-4", "det_ids": ["x"]}\n')
    new = tail.poll()
    assert new == [{"t_ms": 1, "kind": "track.update", "track_id": "trk-4", "det_ids": ["x"]}]


def test_eventlog_attaches_to_bus(tmp_path):
    bus = Bus()
    log = EventLog(tmp_path)
    log.attach(bus)
    bus.publish("alert.created", {"alert_id": "a", "track_id": "t"})
    bus.publish("asset.link", {"asset_id": "drone1", "state": "lost"})
    bus.publish("hud.dirty", 3)  # not logged
    log.close()
    kinds = [json.loads(x)["kind"] for x in (tmp_path / "events.jsonl").read_text().split("\n")
             if x]
    assert kinds == ["alert.created", "asset.link"]


def test_world_projection_valid():
    bus, dirty = Bus(), []
    bus.subscribe("hud.dirty", lambda t, m: dirty.append(m))
    w = World(bus=bus)
    w.teammates["tm-2"] = {"lat": 40.0705, "lon": -88.6305, "callsign": "VIKING 1-2"}
    st = MinimalHudProjector().project(w, 1_795_000_000_000, 0)
    assert isinstance(st, HudState) and st.minimap.entities[0].kind == "self"
    HudState.model_validate_json(st.model_dump_json(), strict=True)
    w.set_operator_heading(90)
    w.set(tak="ok")
    assert dirty == [1, 2]


def test_config_load(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("token: abc\nassets: [{asset_id: drone2, instance: 1}]\n")
    c = CompanionConfig.load(p, allow_text_injection=True)
    assert c.token == "abc" and c.allow_text_injection and c.assets[0].udpin_port() >= 14741
    c.apply_profile({"COM_DL_LOSS_T": 8, "COM_FAIL_ACT_T": 5})
    assert c.com_dl_loss_t == 8.0
