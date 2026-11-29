# WS-F walkthrough: TAK / CoT (D5)

- `companion/edith_companion/tak/`: `cot.py` (XML build/parse, v1 mesh via `takproto`, uids,
  DTG), `events.py` (one builder per §7 row), `guard.py` (scope guard), `link.py`
  (`LinkMonitor`, SQLite `Outbox`), `transports.py` (mesh, mesh-emu, tcp, memory),
  `service.py` (`TakService`: rates, retraction, dismiss disc, outbox recovery, inbound merge).
- `tools/edith_tools/cot_router.py`: fake router (UDP 18088 fan-out, TCP 18087, pong, JSONL log).
- `sim/edith_sim/teammates/`: teammate PLI publisher (VIKING 1-n, `m-s`, `EXERCISE`, 2 s / 120 s).

Try it: `uv run pytest companion/tests/tak tools/tests/f sim/tests/teammates` (the partition,
TCP and multicast tests are `integration`, ~12 s at speed 4).

Behaviour notes: deletes carry the target's stale so a dismiss during an outage survives the
outbox; the dismiss disc blocks only tracks no human has acted on (MARK/reclassify win); a track
that gains `assoc_friend_uid` after it was published is retracted once, then never described.
