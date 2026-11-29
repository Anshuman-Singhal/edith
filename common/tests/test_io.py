"""edith_common.io / paths: tolerant JSONL, tail, record body, YAML 1.2 loader, repo root."""

import json

from edith_common.io import JsonlTail, body, load_yaml, read_jsonl
from edith_common.paths import repo_root


def test_read_jsonl_skips_torn_and_partial(tmp_path):
    p = tmp_path / "e.jsonl"
    p.write_bytes(b'{"a": 1}\n{"torn\n\n{"b": 2}\n{"c": 3}')
    assert read_jsonl(p) == [{"a": 1}, {"b": 2}]
    assert read_jsonl(p, complete_only=False) == [{"a": 1}, {"b": 2}, {"c": 3}]
    assert read_jsonl(tmp_path / "missing.jsonl") == []


def test_tail_decodes_a_character_split_across_polls(tmp_path):
    """RUN-16: a poll that lands inside a multi-byte character must not corrupt the record."""
    p = tmp_path / "e.jsonl"
    line = (json.dumps({"text": "D2 HOLD — NOT SENT"}, ensure_ascii=False) + "\n").encode()
    cut = line.index("—".encode()) + 1                  # inside the 3-byte em dash
    tail = JsonlTail(p)
    assert tail.poll() == []                            # file not there yet
    p.write_bytes(line[:cut])
    assert tail.poll() == []
    with p.open("ab") as f:
        f.write(line[cut:])
    assert tail.poll() == [{"text": "D2 HOLD — NOT SENT"}]
    assert tail.poll() == []


def test_body_and_yaml12():
    assert body({"kind": "x", "body": {"a": 1}}) == {"a": 1}
    assert body({"kind": "alert.created", "alert_id": "a1"})["alert_id"] == "a1"
    assert body({"kind": "x", "body": None}) == {"kind": "x", "body": None}
    assert load_yaml("on: {event: x}\nvideo: off\nok: true") == {
        "on": {"event": "x"}, "video": "off", "ok": True}


def test_repo_root(monkeypatch, tmp_path):
    r = repo_root()
    assert (r / "edith").is_file() and (r / "pyproject.toml").is_file()
    monkeypatch.setenv("EDITH_ROOT", str(tmp_path))
    assert repo_root() == tmp_path.resolve()
