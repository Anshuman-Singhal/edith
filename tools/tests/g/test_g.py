"""WS-G unit tests: registry generation, T13 stats, JPEG fallback, peer, bringup dry-run (D13a)."""

from __future__ import annotations

import asyncio
import io
import json
import os
import struct
import subprocess
import sys

import pytest
from edith_tools.commands import g

ROOT = g.ROOT


def test_registry_19_tests_g0_tags_and_up_to_date():
    reg = g.build_registry()
    assert reg["count"] == 19
    assert [t["id"] for t in reg["tests"]] == [f"T{i}" for i in range(19)]
    assert {t["id"] for t in reg["tests"] if "g0" in t["tags"]} == g.G0_EXPECTED
    assert all(t["pass"] and t["owners"] for t in reg["tests"])
    assert g.cmd_registry(["--check"]) == 0, "run ./edith glasses registry"


def test_t13_stats_latency_definition():
    sent = {i: i * 0.1 for i in range(100)}
    echoes = {i: (i * 0.1 + 0.050, 10.0) for i in range(99)}  # RTT 50 ms incl. 10 ms decode
    s = g.t13_stats(sent, echoes, 15, 10.0)
    assert s["dropped"] == 1 and s["drop_pct"] == 1.0
    assert s["rtt_ms_p95"] == pytest.approx(50.0, abs=0.01)
    assert s["latency_ms_p95"] == pytest.approx((50 - 10) / 2 + 10, abs=0.01)
    assert s["pass"] is False  # decode p95 10 ms is not < 10


def test_pure_jpeg_encoder_decodes():
    Image = pytest.importorskip("PIL.Image")
    data = g.encode_jpeg_pure(64, 32, lambda x, y: ((x * 4) % 256, (y * 8) % 256, 100))
    im = Image.open(io.BytesIO(data))
    im.load()
    assert im.size == (64, 32)
    r, gg, b = im.getpixel((10, 10))
    assert abs(r - 40) < 12 and abs(gg - 80) < 12 and abs(b - 100) < 12


def test_peer_t9_t13_roundtrip(tmp_path):
    aiohttp = pytest.importorskip("aiohttp")
    from aiohttp import web

    async def run():
        peer = g.Peer(tmp_path / "run", "tok", quiet=True)
        runner = web.AppRunner(g.make_app(peer))
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}/v1/selftest"
        async with aiohttp.ClientSession() as s:
            r = await s.get(f"{base}?test=t9&token=bad")
            assert r.status == 401
            async with s.ws_connect(f"{base}?test=t9&token=tok") as ws:
                assert (await ws.receive_json())["type"] == "hello"
                await ws.send_json({"type": "t9.start", "segment": "a b", "source": "MIC", "rate": 16000, "channels": 1})
                await ws.send_bytes(struct.pack("<4h", 1000, -1000, 1000, -1000))
                await ws.send_json({"type": "t9.end", "segment": "a b"})
                saved = await ws.receive_json()
                assert saved["samples"] == 4 and saved["path"].endswith("t9_a_b.wav")
            async with s.ws_connect(f"{base}?test=t13&token=tok") as ws:
                await ws.receive_json()
                await ws.send_json({"type": "t13.start", "fps": 15, "seconds": 1})
                while True:
                    m = await ws.receive()
                    if m.type == aiohttp.WSMsgType.BINARY:
                        fid = struct.unpack(">I", m.data[1:5])[0]
                        assert m.data[0] == 0x0D and m.data[5:7] == b"\xff\xd8"
                        await ws.send_json({"type": "t13.echo", "frame_id": fid, "recv_to_decoded_ms": 1.0})
                    else:
                        res = json.loads(m.data)
                        if res["type"] == "t13.result":
                            break
                assert res["sent"] == 15 and res["dropped"] == 0
            r = await s.get(f"{base}/t11/down?bytes=1000&token=tok")
            assert len(await r.read()) == 1000
        await runner.cleanup()

    asyncio.run(run())
    assert (tmp_path / "run" / "t9_a_b.wav").stat().st_size == 44 + 8


@pytest.mark.parametrize("tier", ["g0", "all"])
def test_bringup_dry_run_validates(tmp_path, tier):
    out = tmp_path / "dry.json"
    p = subprocess.run(["bash", str(ROOT / "tools/bringup.sh"), "--dry-run", "--tier", tier, "--out", str(out)],
                       capture_output=True, text=True, cwd=ROOT)
    assert p.returncode == 0, p.stdout + p.stderr
    assert g.validate_file(ROOT / "docs/bringup/bringup.schema.json", out) == []
    doc = json.loads(out.read_text())
    ids = [s["id"] for s in doc["steps"]]
    assert {"T0", "T1", "T3", "T4", "install", "provision", "pull"} <= set(ids)
    assert ("T2" in ids) == (tier == "all")
    assert ("T15-host" in ids) == ("T18-host" in ids) == (tier == "all")
    assert any("INSTALL_FAILED_UPDATE_INCOMPATIBLE" in s["detail"] for s in doc["steps"])
    assert doc["ok"] is True


def test_committed_dryrun_json_validates():
    assert g.validate_file(ROOT / "docs/bringup/bringup.schema.json", ROOT / "docs/bringup/dryrun.json") == []


def test_main_routes_with_and_without_glasses_prefix(capsys):
    assert g.main(["glasses", "registry", "--check"]) == 0
    assert g.main(["registry", "--check"]) == 0
    assert g.main(["glasses", "nope"]) == 2


def test_standalone_module_runs():
    p = subprocess.run([sys.executable, "-m", "edith_tools.commands.g", "--help"], capture_output=True, text=True,
                       cwd=ROOT, env={"PYTHONPATH": str(ROOT / "tools"), "PATH": "/usr/bin:/bin"})
    assert p.returncode == 0 and "selftest --serve" in p.stdout


def test_bringup_dry_run_hud_provisions_ws_and_token(tmp_path):
    out = tmp_path / "hud.json"
    p = subprocess.run(["bash", str(ROOT / "tools/bringup.sh"), "--dry-run", "--hud", "--token", "tk",
                        "--out", str(out)], capture_output=True, text=True, cwd=ROOT)
    assert p.returncode == 0, p.stdout + p.stderr
    assert g.validate_file(ROOT / "docs/bringup/bringup.schema.json", out) == []
    doc = json.loads(out.read_text())
    assert doc["package"] == g.HUD_PKG and doc["ok"] is True
    prov = next(s for s in doc["steps"] if s["id"] == "provision")
    assert prov["status"] == "pass" and "ws://192.0.2.10:7400/v1/ws" in prov["detail"]


def test_bringup_hud_extra_overrides_persist_across_provisioning(tmp_path):
    """GLS-10: --extra k=v reaches `am start` and is re-sent on every later --hud (e.g. after a reinstall);
    k= removes the key from the saved set and, with one empty extra, from the device's prefs (R2-2)."""
    env = {**os.environ, "EDITH_HUD_OVERRIDES": str(tmp_path / "ov.json")}

    def run(*extra):
        out = tmp_path / "hud.json"
        p = subprocess.run(["bash", str(ROOT / "tools/bringup.sh"), "--dry-run", "--hud", "--token", "tk", "--out", str(out),
                            *[a for kv in extra for a in ("--extra", kv)]], capture_output=True, text=True, cwd=ROOT, env=env)
        return p, (json.loads(out.read_text()) if out.is_file() else None)

    p, doc = run("touch_slop_px=30", "slide_axes=xy", "pose_remap=-y,x")
    assert p.returncode == 0, p.stdout + p.stderr
    cmd = doc["provisioning"]["command"]
    assert "--es touch_slop_px 30" in cmd and "--es slide_axes xy" in cmd and "--es pose_remap -y,x" in cmd
    assert json.loads((tmp_path / "ov.json").read_text()) == {"pose_remap": "-y,x", "slide_axes": "xy", "touch_slop_px": "30"}
    p, doc = run()                                            # a later provisioning (reinstall) re-sends them
    assert "--es touch_slop_px 30" in doc["provisioning"]["command"]
    p, doc = run("slide_axes=")                               # k= drops one, on the device too (R2-2)
    cmd = doc["provisioning"]["command"]
    assert "--es slide_axes ''" in cmd and "--es slide_axes xy" not in cmd and "touch_slop_px 30" in cmd
    assert "slide_axes" not in json.loads((tmp_path / "ov.json").read_text())
    p, doc = run()                                            # sent once: later provisionings leave it out
    assert "slide_axes" not in doc["provisioning"]["command"]
    assert "tk" not in (tmp_path / "ov.json").read_text()     # the token is never saved
    p, _ = run("token=leak")
    assert p.returncode != 0


def test_merge_sums_keeps_selftest_and_replaces_hud_lines():
    old = f"{'a' * 64}  {g.SELFTEST_APK_NAME}\n{'b' * 64}  edith-hud-generic-debug.apk\n"
    new = g.merge_sums(old, {"edith-hud-generic-debug.apk": "c" * 64, "edith-hud-rayneo-debug.apk": "d" * 64})
    assert new.splitlines() == [f"{'a' * 64}  {g.SELFTEST_APK_NAME}", f"{'d' * 64}  edith-hud-rayneo-debug.apk",
                                f"{'c' * 64}  edith-hud-generic-debug.apk"]
    assert g.merge_sums("", {}) == ""


def test_dex_ffalcon_check(tmp_path):
    import zipfile

    for name, body, want in (("r.apk", b"dex\n035\x00...Lcom/ffalcon/mercury/android/sdk/MercurySDK;", True),
                             ("g.apk", b"dex\n035\x00...Ledith/platform/generic/GenericPlatform;", False)):
        apk = tmp_path / name
        with zipfile.ZipFile(apk, "w") as z:
            z.writestr("classes.dex", b"dex\n035\x00")
            z.writestr("classes2.dex", body)
            z.writestr("res/raw/x.bin", b"Lcom/ffalcon/")       # not dex: ignored
        assert g.dex_has_ffalcon(apk) is want


# ---- D13b ---------------------------------------------------------------------------------


def test_registry_d13b_checks_additions_and_checklist_thresholds():
    reg = g.build_registry()
    assert all(t["implemented"] for t in reg["tests"])
    by = {t["id"]: t for t in reg["tests"]}
    assert any("Circle-aspect" in c for c in by["T5"]["checks"])
    assert any("triple-tap" in c for c in by["T7"]["checks"]) and any("≤100 ms" in c for c in by["T7"]["checks"])
    assert all(x in " ".join(by["T16"]["checks"]) for x in ("fg", "friend", "#FFD400", "#FF3030"))
    assert all(x in " ".join(by["T18"]["checks"]) for x in ("CURRENT_NOW", "sign", "units", "update period"))
    assert [a["id"] for a in reg["additions"]] == list(g.ADDITION_IDS)
    assert all(a["pass"] and a["owners"] for a in reg["additions"])
    md = g.render_checklist(reg)
    for t in reg["tests"]:  # owner and threshold per test in the summary table
        assert f"| {t['id']} | {t['tier']} | {', '.join(t['owners'])} | {t['name']} | {g._md_cell(t['pass'])} |" in md
    for a in ("B1", "B4", "B6", "BT", "LUM", "LEAK"):
        assert f"## {a} — " in md
    assert "## T9 command card" in md and "\n20. " in md


def test_b6_prompts_committed_and_regenerable():
    doc = g.load_b6()
    assert doc["count"] == 100 and len(doc["prompts"]) == 100
    assert all(p["text"] and p["expect"]["result"] == "ok" for p in doc["prompts"])
    assert len({p["id"] for p in doc["prompts"]}) == 100
    assert g.build_b6_prompts()["prompts"][0]["text"] == doc["prompts"][0]["text"]


def test_results_schema_accepts_additions(tmp_path):
    doc = {"schema": "edith.bringup.results/v1", "run_id": "20261201T000000Z", "created_at": "2026-12-01T00:00:00Z",
           "updated_at": "2026-12-01T00:00:00Z", "app": {"package": "p", "flavor": "jvm-test", "version_name": "x",
                                                         "version_code": 2, "platform": "jvm"},
           "device": {}, "display": {}, "provisioning": {}, "tests": {}}
    for tid in ("T18", "B6", "BT", "LUM", "LEAK"):
        doc["tests"][tid] = {"id": tid, "name": tid, "status": "measured", "started_at": "2026-12-01T00:00:00Z",
                             "ended_at": None, "metrics": {}, "errors": [], "operator": {}}
    f = tmp_path / "r.json"
    f.write_text(json.dumps(doc))
    assert g.validate_file(ROOT / "docs/bringup/results.schema.json", f) == []
    doc["tests"]["X1"] = doc["tests"]["BT"] | {"id": "X1"}
    f.write_text(json.dumps(doc))
    assert g.validate_file(ROOT / "docs/bringup/results.schema.json", f) != []


def test_t13_jitter():
    sent = {i: i * 0.1 for i in range(4)}
    echoes = {0: (0.010, 1.0), 1: (0.130, 1.0), 2: (0.210, 1.0), 3: (0.340, 1.0)}  # RTT 10, 30, 10, 40 ms
    assert g.t13_stats(sent, echoes, 10, 0.4)["rtt_jitter_ms"] == pytest.approx((20 + 20 + 30) / 3, abs=0.01)


def test_wer():
    assert g.wer(["a", "b", "c"], ["a", "x", "c"]) == pytest.approx(1 / 3)
    assert g.wer(["a", "b"], []) == 1.0 and g.wer([], ["a"]) is None


def test_peer_t12_drop_refuse_reconnect_and_t9_meta(tmp_path):
    aiohttp = pytest.importorskip("aiohttp")
    from aiohttp import web

    async def run():
        peer = g.Peer(tmp_path / "run", None, quiet=True)
        runner = web.AppRunner(g.make_app(peer))
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}/v1/selftest"
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(f"{base}?test=t12") as ws:
                await ws.receive_json()
                await ws.send_json({"type": "t12.ping", "seq": 1})
                assert (await ws.receive_json()) == {"type": "t12.pong", "seq": 1}
                await ws.send_json({"type": "t12.drop", "down_s": 0.5})
                m = await ws.receive()
                assert m.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING)
            r = await s.get(f"{base}?test=t12")
            assert r.status == 503
            await asyncio.sleep(0.6)
            async with s.ws_connect(f"{base}?test=t12") as ws:
                assert (await ws.receive_json())["type"] == "hello"
                rec = await ws.receive_json()
                assert rec["type"] == "t12.reconnected" and 0 <= rec["reconnect_ms"] < 3000
                assert rec["refused_ms"] == pytest.approx(500, abs=1)
            async with s.ws_connect(f"{base}?test=b6") as ws:
                await ws.receive_json()
                meta = {"set": "b6", "speaker": "S1", "env": "indoor", "consent": True, "expect_text": "drone two land",
                        "expect": {"result": "ok", "kind": "command", "verb": "land", "asset_ref": "drone2"}}
                await ws.send_json({"type": "t9.start", "segment": "b6_S1_indoor_003", "source": "VOICE_RECOGNITION",
                                    "rate": 16000, "channels": 1, "meta": meta})
                await ws.send_bytes(struct.pack("<1600h", *([500, -500] * 800)))
                await ws.send_json({"type": "t9.end", "segment": "b6_S1_indoor_003"})
                assert (await ws.receive_json())["samples"] == 1600
        await runner.cleanup()

    asyncio.run(run())
    rows = [json.loads(x) for x in (tmp_path / "run" / "t9.jsonl").read_text().splitlines()]
    assert rows[-1]["meta"]["speaker"] == "S1" and rows[-1]["test"] == "b6"
    t12 = [json.loads(x) for x in (tmp_path / "run" / "t12.jsonl").read_text().splitlines()]
    assert [r["type"] for r in t12] == ["t12.drop", "t12.reconnected"]
    # offline scoring with a stub ASR (Moonshine on the laptop in real use)
    res = g.score_voice(tmp_path / "run", lambda _p: "Drone 2, land.")
    row = res["rows"][0]
    assert row["set"] == "b6" and row["audio_s"] == pytest.approx(0.1) and row["rtf"] is not None
    assert row["wer"] == 0.0, row
    assert res["groups"]["b6/S1/indoor"]["n"] == 1


def test_bringup_dry_run_t18_benchmark_model(tmp_path):
    out = tmp_path / "b.json"
    (tmp_path / "bm").write_text("fake")
    (tmp_path / "m.tflite").write_text("fake")
    p = subprocess.run(["bash", str(ROOT / "tools/bringup.sh"), "--dry-run", "--tier", "all", "--out", str(out),
                        "--benchmark-model", str(tmp_path / "bm"), "--model", str(tmp_path / "m.tflite")],
                       capture_output=True, text=True, cwd=ROOT)
    assert p.returncode == 0, p.stdout + p.stderr
    steps = [s for s in json.loads(out.read_text())["steps"] if s["id"] == "T18-host"]
    assert [s["status"] for s in steps] == ["info", "info"]
    assert set(steps[1]["data"]) == {"cpu", "gpu", "nnapi", "model"}


def test_archive_previous_selftest(tmp_path):
    dst, src = tmp_path / g.SELFTEST_APK_NAME, tmp_path / "new.apk"
    src.write_bytes(b"new")
    assert g.archive_previous(dst, src) is None          # nothing to keep
    dst.write_bytes(b"old")
    arch = g.archive_previous(dst, src)
    assert arch is not None and arch.read_bytes() == b"old" and arch.parent.name == "archive"
    dst.write_bytes(b"new")
    assert g.archive_previous(dst, src) is None          # same bytes
