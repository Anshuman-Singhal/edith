"""WS-G CLI: `./edith glasses ...` (PLAN §3.8, §4.3, §4.5; D13a, D13b).

    glasses selftest --serve [--port 7400] [--host 0.0.0.0] [--token T] [--out runs/bringup]
    glasses selftest [bringup.sh args]      # run tools/bringup.sh (default --tier g0)
    glasses install [--ip IP] [--serial S]  # bringup.sh --install-only
    glasses pull [--serial S]               # bringup.sh --pull-only
    glasses build [--generic]               # :selftest:assembleRayneoDebug + :app-android (D12) both flavors
    glasses test                            # registry check + JVM/Robolectric tests + APKs + aapt2 + dex checks
    glasses golden                          # WS-H goldens (when hud-core exists)
    glasses dist [--selftest] [--no-build] [--rebuild-selftest] [--out DIR]
                                            # dist/edith-hud-{rayneo,generic}-debug.apk (+ selftest) + SHA256SUMS;
                                            # --rebuild-selftest: only the selftest (old one -> dist/archive/)
    glasses check-apk <apk> [--generic]     # aapt2 manifest checks (C106) + com.ffalcon dex check
    glasses registry [--check]              # regenerate registry.json + CHECKLIST.md from TESTS.md
    glasses validate --schema S FILE...     # JSON Schema validation (results/dryrun)
    glasses b6-prompts [--check]            # regenerate registry/b6_commands.json (B6 prompts, T9 card)
    glasses score-voice [RUN_DIR] [--engine moonshine|none]
                                            # offline ASR scoring of peer WAVs (T9 card, B4, B6; B5 laptop RTF)

The `--serve` host peer is pure Python + aiohttp (no companion dependency, C104). Its wire
protocol is docs/bringup/PROTOCOL.md. Runnable standalone: `python -m edith_tools.commands.g`.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import time
import wave
from datetime import UTC, datetime
from pathlib import Path

# --------------------------------------------------------------------------------------------
# paths


def repo_root() -> Path:
    env = os.environ.get("EDITH_ROOT")
    if env:
        return Path(env).resolve()
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "glasses").is_dir() and (parent / "docs" / "bringup").is_dir():
            return parent
    return Path.cwd()


ROOT = repo_root()
GLASSES = ROOT / "glasses"
BRINGUP = ROOT / "docs" / "bringup"
TESTS_MD = BRINGUP / "TESTS.md"
REGISTRY_JSON = BRINGUP / "registry" / "registry.json"
CHECKLIST_MD = BRINGUP / "CHECKLIST.md"
B6_JSON = BRINGUP / "registry" / "b6_commands.json"    # ships in the APK as an asset (B6, T9 card)
INTENT_FIXTURES = ROOT / "companion" / "tests" / "intent" / "fixtures"
B6_COUNT = 100
T9_CARD_COUNT = 20
SELFTEST_APK_NAME = "edith-selftest-rayneo-debug.apk"
SELFTEST_PKG = "edith.selftest"
HUD_PKG = "edith.glasses"            # app-android applicationId (generic flavor: edith.glasses.generic)
HUD_APK_NAMES = {"rayneo": "edith-hud-rayneo-debug.apk", "generic": "edith-hud-generic-debug.apk"}


def _ts() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------------------------
# registry (generated from the normative TESTS.md, C104)

HOST_TESTS = {"T0", "T1", "T2", "T3", "T4"}
# Host side: bringup.sh; APK side: SelfTestActivity. D13a did T5/6/7/9/11/13/14; D13b the rest.
IMPLEMENTED = HOST_TESTS | {f"T{i}" for i in range(5, 19)}
G0_EXPECTED = {"T0", "T5", "T6", "T7", "T9", "T13", "T14"}
ADDITION_IDS = ("B1", "B2", "B3", "B4", "B5", "B6", "BT", "LUM", "LEAK")


def _cells(line: str, n: int) -> list[str]:
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    if len(cells) != n:
        raise ValueError(f"TESTS.md row has {len(cells)} cells, expected {n}: {line}")
    return cells


def _section(text: str, title: str) -> str:
    m = re.search(rf"^## {re.escape(title)}\b.*?$(.*?)(?=^## |\Z)", text, re.M | re.S)
    return m.group(1) if m else ""


def parse_tests_md(text: str) -> list[dict]:
    checks: dict[str, list[str]] = {}
    for m in re.finditer(r"^- \*\*(T\d+)\*\* (.+)$", _section(text, "Checks"), re.M):
        checks.setdefault(m.group(1), []).append(m.group(2).strip())
    tests = []
    for line in text.splitlines():
        if not re.match(r"^\|\s*T\d+\s*\|", line):
            continue
        tid, tier, owner, name, procedure, passc = _cells(line, 6)
        tier = "g0" if tier.lower() == "g0" else "all"
        tests.append({
            "id": tid,
            "name": name,
            "tier": tier,
            "tags": ["g0"] if tier == "g0" else [],
            "owners": [o.strip() for o in owner.split(",") if o.strip()],
            "runner": "host" if tid in HOST_TESTS else "apk",
            "procedure": procedure,
            "pass": passc,
            "checks": checks.get(tid, []),
            "implemented": tid in IMPLEMENTED,
        })
    unknown = set(checks) - {t["id"] for t in tests}
    if unknown:
        raise ValueError(f"TESTS.md checks for unknown tests: {sorted(unknown)}")
    return tests


def parse_additions(text: str) -> list[dict]:
    out = []
    for line in _section(text, "Additions").splitlines():
        m = re.match(r"^\|\s*([A-Z]+[0-9]*)\s*\|", line)
        if not m or m.group(1) == "ID":
            continue
        aid, owner, name, procedure, passc, where = _cells(line, 6)
        out.append({"id": aid, "name": name, "owners": [o.strip() for o in owner.split(",") if o.strip()],
                    "procedure": procedure, "pass": passc, "runs_in": where})
    return out


def build_registry() -> dict:
    text = TESTS_MD.read_text()
    tests = parse_tests_md(text)
    return {
        "schema": "edith.bringup.registry/v1",
        "generated_from": "docs/bringup/TESTS.md",
        "tests_md_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "generator": "./edith glasses registry",
        "count": len(tests),
        "tests": tests,
        "additions": parse_additions(text),
    }


def _md_cell(s: str) -> str:
    return s.replace("|", "\\|")


def render_checklist(reg: dict) -> str:
    out = [
        "# Bring-up checklist (generated — do not edit)",
        "",
        "Generated by `./edith glasses registry` from [TESTS.md](TESTS.md), which is normative.",
        "Edit tests there and regenerate. How to install and run everything: [INSTALL.md](INSTALL.md).",
        "",
        "Fill in one copy per session (print it or copy it into your notes). `g0` = needed for",
        "session 1 (the Dec 10 G0 gate). \"Runs in\" says where the test lives: `bringup.sh` on the",
        "laptop, or the selftest APK on the glasses. The threshold column is the pass criterion;",
        "each test's section lists its checks with the thresholds in bold.",
        "",
        "Session: ________  Date: ________  Glasses serial: ________  APK SHA256 checked: [ ]",
        "",
        "| # | Tier | Owner | Test | Threshold (pass) | Runs in | Done |",
        "|---|---|---|---|---|---|---|",
    ]
    for t in reg["tests"]:
        where = "bringup.sh" if t["runner"] == "host" else "selftest APK"
        if t["id"] == "T18":
            where += " + bringup.sh"
        if not t["implemented"]:
            where += " (manual)"
        out.append(f"| {t['id']} | {t['tier']} | {', '.join(t['owners'])} | {t['name']} | {_md_cell(t['pass'])} "
                   f"| {where} | [ ] |")
    adds = reg.get("additions", [])
    if adds:
        out += ["", "Additions (voice B1–B6, BT key, HUD luminance and leakage):", "",
                "| ID | Owner | Item | Threshold (pass) | Runs in | Done |", "|---|---|---|---|---|---|"]
        out += [f"| {a['id']} | {', '.join(a['owners'])} | {a['name']} | {_md_cell(a['pass'])} | {a['runs_in']} | [ ] |"
                for a in adds]
    out.append("")
    for t in reg["tests"]:
        where = "`tools/bringup.sh` (laptop)" if t["runner"] == "host" else "selftest APK (glasses)"
        impl = "" if t["implemented"] else " — not automated; do it by hand and write the numbers down"
        out += [
            f"## {t['id']} — {t['name']}" + (" `g0`" if "g0" in t["tags"] else ""),
            "",
            f"Owner: **{', '.join(t['owners'])}** · Runs in: {where}{impl}",
            "",
            f"- [ ] **Procedure:** {t['procedure']}",
            f"- [ ] **Pass:** {t['pass']}",
            *[f"- [ ] Check: {c}" for c in t.get("checks", [])],
            "- Result: [ ] pass  [ ] fail  [ ] blocked — measured values: ______________________",
            "- Notes: ____________________________________________________________",
            "",
        ]
    try:
        card = load_b6()["prompts"][:T9_CARD_COUNT]
    except (OSError, ValueError, KeyError):
        card = []
    if card:
        out += ["## T9 command card (print it; the wearer reads these in order)", "",
                "Generated from `registry/b6_commands.json` (the first 20 B6 prompts). The APK sends this text",
                "with the `commands` segment, so `./edith glasses score-voice` can compute the quiet WER.", ""]
        out += [f"{c['n']}. {c['text']}" for c in card] + [""]
    for a in adds:
        out += [
            f"## {a['id']} — {a['name']} (addition)",
            "",
            f"Owner: **{', '.join(a['owners'])}** · Runs in: {a['runs_in']}",
            "",
            f"- [ ] **Procedure:** {a['procedure']}",
            f"- [ ] **Pass:** {a['pass']}",
            "- Result: [ ] pass  [ ] fail  [ ] blocked — measured values: ______________________",
            "- Notes: ____________________________________________________________",
            "",
        ]
    return "\n".join(out)


def build_b6_prompts(n: int = B6_COUNT) -> dict:
    """B6 prompt set: `n` grammar commands (spoken form, with the expected parse) drawn round-robin
    over (kind, verb) from WS-C's synthetic intent fixtures. The first T9_CARD_COUNT are the T9
    command card. Regenerate with `./edith glasses b6-prompts` (not on every fixture change)."""
    src = INTENT_FIXTURES / "synthetic.jsonl"
    rows = [json.loads(line) for line in src.read_text().splitlines() if line.strip()]
    ok = [r for r in rows if r.get("profile") == "spoken" and r["expect"].get("result") == "ok"
          and len(r["text"]) <= 110]
    groups: dict[tuple, list[dict]] = {}
    for r in sorted(ok, key=lambda r: r["id"]):
        groups.setdefault((r["expect"].get("kind"), r["expect"].get("verb")), []).append(r)
    order = sorted(groups)
    picked: list[dict] = []
    while len(picked) < n and any(groups.values()):
        for k in order:
            if groups[k] and len(picked) < n:
                picked.append(groups[k].pop(0))
    return {
        "schema": "edith.bringup.b6/v1",
        "generated_from": "companion/tests/intent/fixtures/synthetic.jsonl",
        "generator": "./edith glasses b6-prompts",
        "count": len(picked), "t9_card": T9_CARD_COUNT,
        "prompts": [{"n": i + 1, "id": r["id"], "text": r["text"], "expect": r["expect"]}
                    for i, r in enumerate(picked)],
    }


def load_b6() -> dict:
    return json.loads(B6_JSON.read_text())


def cmd_b6_prompts(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="edith glasses b6-prompts")
    ap.add_argument("--check", action="store_true", help="only check the committed file")
    a = ap.parse_args(argv)
    if a.check:
        return 0 if _b6_problem() is None else 1
    doc = build_b6_prompts()
    B6_JSON.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    print(f"b6-prompts: wrote {B6_JSON.relative_to(ROOT)} ({doc['count']} prompts)")
    return 0


def _b6_problem() -> str | None:
    try:
        doc = load_b6()
    except (OSError, ValueError) as e:
        return f"{B6_JSON.relative_to(ROOT)} unreadable ({e}); run ./edith glasses b6-prompts"
    if doc.get("count") != B6_COUNT or len(doc.get("prompts", [])) != B6_COUNT:
        return f"{B6_JSON.relative_to(ROOT)}: expected {B6_COUNT} prompts"
    return None


def cmd_registry(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="edith glasses registry")
    ap.add_argument("--check", action="store_true", help="fail if generated files are stale")
    a = ap.parse_args(argv)
    reg = build_registry()
    want_json = json.dumps(reg, indent=2, ensure_ascii=False) + "\n"
    want_md = render_checklist(reg)
    ids = [t["id"] for t in reg["tests"]]
    g0 = {t["id"] for t in reg["tests"] if "g0" in t["tags"]}
    problems = []
    if ids != [f"T{i}" for i in range(19)]:
        problems.append(f"expected T0..T18, got {ids}")
    if g0 != G0_EXPECTED:
        problems.append(f"g0 tags {sorted(g0)} != {sorted(G0_EXPECTED)}")
    for t in reg["tests"]:
        if not t["pass"] or not t["owners"]:
            problems.append(f"{t['id']}: missing pass criterion or owner")
    if tuple(a["id"] for a in reg["additions"]) != ADDITION_IDS:
        problems.append(f"additions {[a['id'] for a in reg['additions']]} != {list(ADDITION_IDS)}")
    for ad in reg["additions"]:
        if not ad["pass"] or not ad["owners"]:
            problems.append(f"{ad['id']}: missing pass criterion or owner")
    b6p = _b6_problem()
    if b6p:
        problems.append(b6p)
    if problems:
        print("registry: TESTS.md problems:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 1
    if a.check:
        stale = [p for p, want in ((REGISTRY_JSON, want_json), (CHECKLIST_MD, want_md))
                 if not p.is_file() or p.read_text() != want]
        if stale:
            print("registry: stale (run ./edith glasses registry): "
                  + ", ".join(str(p.relative_to(ROOT)) for p in stale), file=sys.stderr)
            return 1
        print(f"registry: OK ({len(ids)} tests, g0={sorted(g0, key=lambda s: int(s[1:]))})")
        return 0
    REGISTRY_JSON.parent.mkdir(parents=True, exist_ok=True)
    REGISTRY_JSON.write_text(want_json)
    CHECKLIST_MD.write_text(want_md)
    print(f"registry: wrote {REGISTRY_JSON.relative_to(ROOT)} and {CHECKLIST_MD.relative_to(ROOT)} "
          f"({len(ids)} tests)")
    return 0


# --------------------------------------------------------------------------------------------
# JSON Schema validation


def validate_file(schema_path: Path, doc_path: Path) -> list[str]:
    import jsonschema  # pinned in D0

    schema = json.loads(schema_path.read_text())
    doc = json.loads(doc_path.read_text())
    v = jsonschema.Draft202012Validator(schema)
    return [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
            for e in sorted(v.iter_errors(doc), key=lambda e: list(map(str, e.absolute_path)))]


def cmd_validate(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="edith glasses validate")
    ap.add_argument("--schema", required=True, type=Path)
    ap.add_argument("files", nargs="+", type=Path)
    a = ap.parse_args(argv)
    rc = 0
    for f in a.files:
        errs = validate_file(a.schema, f)
        if errs:
            rc = 1
            print(f"INVALID {f}:\n  " + "\n  ".join(errs[:20]))
        else:
            print(f"valid {f} against {a.schema.name}")
    return rc


# --------------------------------------------------------------------------------------------
# JPEG frames for T13 (Pillow when available; a tiny pure-Python baseline encoder otherwise)

_ZIGZAG = [0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5, 12, 19, 26, 33, 40, 48, 41, 34,
           27, 20, 13, 6, 7, 14, 21, 28, 35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44,
           51, 58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63]
_QL = [16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55, 14, 13, 16, 24, 40, 57, 69,
       56, 14, 17, 22, 29, 51, 87, 80, 62, 18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104,
       113, 92, 49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99]
_QC = [17, 18, 24, 47, 99, 99, 99, 99, 18, 21, 26, 66, 99, 99, 99, 99, 24, 26, 56, 99, 99, 99, 99,
       99, 47, 66, 99, 99, 99, 99, 99, 99] + [99] * 32
_DC_L = ([0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0], list(range(12)))
_DC_C = ([0, 3, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0], list(range(12)))
_AC_L = ([0, 2, 1, 3, 3, 2, 4, 3, 5, 5, 4, 4, 0, 0, 1, 0x7D], bytes.fromhex(
    "01020300041105122131410613516107227114328191a1082342b1c11552d1f02433627282090a161718191a25262728"
    "292a3435363738393a434445464748494a535455565758595a636465666768696a737475767778797a83848586878889"
    "8a92939495969798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae1e2"
    "e3e4e5e6e7e8e9eaf1f2f3f4f5f6f7f8f9fa"))
_AC_C = ([0, 2, 1, 2, 4, 4, 3, 4, 7, 5, 4, 4, 0, 1, 2, 0x77], bytes.fromhex(
    "000102031104052131061241510761711322328108144291a1b1c109233352f0156272d10a162434e125f11718191a"
    "262728292a35363738393a434445464748494a535455565758595a636465666768696a737475767778797a8283848586"
    "8788898a92939495969798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9"
    "dae2e3e4e5e6e7e8e9eaf2f3f4f5f6f7f8f9fa"))
_COS = [[(math.sqrt(0.5) if u == 0 else 1.0) * 0.5 * math.cos((2 * x + 1) * u * math.pi / 16)
         for x in range(8)] for u in range(8)]


def _huff(spec):
    bits, vals = spec
    codes, code, k = {}, 0, 0
    for length in range(1, 17):
        for _ in range(bits[length - 1]):
            codes[vals[k]] = (code, length)
            code += 1
            k += 1
        code <<= 1
    return codes


def _qtable(base: list[int], quality: int) -> list[int]:
    s = 5000 / quality if quality < 50 else 200 - 2 * quality
    return [min(255, max(1, (b * s + 50) // 100)) for b in base]


class _Bits:
    def __init__(self) -> None:
        self.out = bytearray()
        self.acc = 0
        self.n = 0

    def put(self, code: int, length: int) -> None:
        self.acc = (self.acc << length) | (code & ((1 << length) - 1))
        self.n += length
        while self.n >= 8:
            self.n -= 8
            b = (self.acc >> self.n) & 0xFF
            self.out.append(b)
            if b == 0xFF:
                self.out.append(0)

    def flush(self) -> bytes:
        if self.n:
            self.put((1 << (8 - self.n)) - 1, 8 - self.n)
        return bytes(self.out)


def _bitcat(v: int) -> tuple[int, int]:
    n = abs(v).bit_length()
    return n, (v if v >= 0 else v + (1 << n) - 1)


def encode_jpeg_pure(w: int, h: int, pixel, quality: int = 75) -> bytes:
    """Baseline JPEG, YCbCr 4:2:0. `pixel(x, y) -> (r, g, b)`. w and h must be multiples of 16."""
    assert w % 16 == 0 and h % 16 == 0
    ql, qc = _qtable(_QL, quality), _qtable(_QC, quality)
    hdl, hac, cdl, cac = _huff(_DC_L), _huff(_AC_L), _huff(_DC_C), _huff(_AC_C)
    Y = [[0.0] * w for _ in range(h)]
    Cb = [[0.0] * (w // 2) for _ in range(h // 2)]
    Cr = [[0.0] * (w // 2) for _ in range(h // 2)]
    for y in range(h):
        for x in range(w):
            r, g, b = pixel(x, y)
            Y[y][x] = 0.299 * r + 0.587 * g + 0.114 * b - 128
            if x % 2 == 0 and y % 2 == 0:
                Cb[y // 2][x // 2] = -0.1687 * r - 0.3313 * g + 0.5 * b
                Cr[y // 2][x // 2] = 0.5 * r - 0.4187 * g - 0.0813 * b
    bits = _Bits()
    prev = [0, 0, 0]

    def block(plane, bx, by, q, dct, act, ci):
        blk = [plane[by + j][bx:bx + 8] for j in range(8)]
        first = blk[0][0]
        if all(v == first for row in blk for v in row):  # flat fast path: DC only
            coef = [0] * 64
            coef[0] = round(8 * first / q[0])
        else:
            tmp = [[sum(_COS[u][x] * blk[j][x] for x in range(8)) for u in range(8)] for j in range(8)]
            f = [[sum(_COS[v][j] * tmp[j][u] for j in range(8)) for u in range(8)] for v in range(8)]
            coef = [round(f[k // 8][k % 8] / q[k]) for k in _ZIGZAG]
        diff = coef[0] - prev[ci]
        prev[ci] = coef[0]
        n, v = _bitcat(diff)
        bits.put(*dct[n])
        if n:
            bits.put(v, n)
        run = 0
        for k in range(1, 64):
            c = coef[k]
            if c == 0:
                run += 1
                continue
            while run > 15:
                bits.put(*act[0xF0])
                run -= 16
            n, v = _bitcat(c)
            bits.put(*act[(run << 4) | n])
            bits.put(v, n)
            run = 0
        if run:
            bits.put(*act[0x00])

    for my in range(0, h, 16):
        for mx in range(0, w, 16):
            for dy in (0, 8):
                for dx in (0, 8):
                    block(Y, mx + dx, my + dy, ql, hdl, hac, 0)
            block(Cb, mx // 2, my // 2, qc, cdl, cac, 1)
            block(Cr, mx // 2, my // 2, qc, cdl, cac, 2)
    data = bits.flush()

    def seg(marker: int, payload: bytes) -> bytes:
        return struct.pack(">HH", marker, len(payload) + 2) + payload

    def dht(cls_id: int, spec) -> bytes:
        return bytes([cls_id]) + bytes(spec[0]) + bytes(spec[1])

    out = b"\xff\xd8"
    out += seg(0xFFE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")
    out += seg(0xFFDB, b"\x00" + bytes(ql[k] for k in _ZIGZAG) + b"\x01" + bytes(qc[k] for k in _ZIGZAG))
    out += seg(0xFFC0, struct.pack(">BHHB", 8, h, w, 3) + b"\x01\x22\x00\x02\x11\x01\x03\x11\x01")
    out += seg(0xFFC4, dht(0x00, _DC_L) + dht(0x10, _AC_L) + dht(0x01, _DC_C) + dht(0x11, _AC_C))
    out += seg(0xFFDA, b"\x03\x01\x00\x02\x11\x03\x11\x00\x3f\x00")
    return out + data + b"\xff\xd9"


def make_t13_frames(n: int = 8, w: int = 320, h: int = 240) -> list[bytes]:
    """`n` distinct test frames: a gradient field with a moving bright bar (frame motion)."""
    try:
        import io

        from PIL import Image, ImageDraw

        frames = []
        for i in range(n):
            img = Image.new("RGB", (w, h))
            px = img.load()
            for y in range(h):
                for x in range(w):
                    px[x, y] = ((x * 255) // w, (y * 255) // h, ((x ^ y) * 7 + i * 13) & 0xFF)
            d = ImageDraw.Draw(img)
            bx = (i * w // n)
            d.rectangle([bx, 0, bx + w // n - 1, h - 1], fill=(255, 255, 255))
            d.rectangle([8, 8, w - 9, h - 9], outline=(255, 48, 48), width=2)
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=75)
            frames.append(buf.getvalue())
        return frames
    except ImportError:
        frames = []
        for i in range(n):
            bx0, bx1 = i * w // n, (i + 1) * w // n

            def pixel(x, y, bx0=bx0, bx1=bx1):
                if bx0 <= x < bx1:
                    return (255, 255, 255)
                return ((x // 16) * 16 * 255 // w, (y // 16) * 16 * 255 // h, 96)

            frames.append(encode_jpeg_pure(w, h, pixel))
        return frames


# --------------------------------------------------------------------------------------------
# selftest --serve: host peer for T9 / T11 / T13 (C104, docs/bringup/PROTOCOL.md)


def _pct(vals: list[float], p: float) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    return s[max(1, min(len(s), math.ceil(p / 100 * len(s)))) - 1]


def _r(v):
    return None if v is None else round(v, 3)


def _jitter(rtt_by_id: dict[int, float]) -> float | None:
    """B3 jitter: mean |RTT(i) - RTT(prev)| over echoed frames in frame order (RFC 3550 style)."""
    v = [rtt_by_id[k] for k in sorted(rtt_by_id)]
    if len(v) < 2:
        return None
    return sum(abs(b - a) for a, b in zip(v, v[1:], strict=False)) / (len(v) - 1)


def t13_stats(sent: dict[int, float], echoes: dict[int, tuple[float, float]], fps: int,
              send_span_s: float) -> dict:
    """T13 statistics (TESTS.md §T13 latency definition).

    sent: frame_id -> peer send time (s); echoes: frame_id -> (peer echo-receive time (s),
    glasses recv→decoded ms). RTT = echo_rx - send (peer clock only). One-way latency estimate
    = (RTT - decode)/2 + decode, i.e. half the network round trip plus the decode time.
    """
    rtt, dec, lat = [], [], []
    by_id: dict[int, float] = {}
    for fid, (t_rx, d_ms) in echoes.items():
        if fid not in sent:
            continue
        r_ms = (t_rx - sent[fid]) * 1000
        by_id[fid] = r_ms
        rtt.append(r_ms)
        dec.append(d_ms)
        lat.append(max(0.0, r_ms - d_ms) / 2 + d_ms)
    n_sent = len(sent)
    n_echo = len([f for f in echoes if f in sent])
    dropped = n_sent - n_echo
    drop_pct = 100.0 * dropped / n_sent if n_sent else None
    res = {
        "sent": n_sent, "echoed": n_echo, "dropped": dropped, "drop_pct": _r(drop_pct),
        "fps_requested": fps, "achieved_fps": _r(n_sent / send_span_s) if send_span_s > 0 else None,
        "rtt_ms_p50": _r(_pct(rtt, 50)), "rtt_ms_p95": _r(_pct(rtt, 95)), "rtt_ms_max": _r(max(rtt) if rtt else None),
        "rtt_jitter_ms": _r(_jitter(by_id)),
        "decode_ms_p50": _r(_pct(dec, 50)), "decode_ms_p95": _r(_pct(dec, 95)),
        "latency_ms_p50": _r(_pct(lat, 50)), "latency_ms_p95": _r(_pct(lat, 95)),
        "latency_definition": "(rtt - decode)/2 + decode, rtt on the peer clock only",
        "thresholds": {"latency_ms_p95_max": 150, "drop_pct_max": 2, "decode_ms_p95_max": 10},
    }
    res["pass"] = bool(
        n_sent and res["latency_ms_p95"] is not None and res["latency_ms_p95"] <= 150
        and drop_pct is not None and drop_pct < 2 and res["decode_ms_p95"] is not None
        and res["decode_ms_p95"] < 10)
    return res


class Peer:
    """State for one `selftest --serve` run; files go to `run_dir` (runs/bringup/<ts>/)."""

    def __init__(self, run_dir: Path, token: str | None, quiet: bool = False) -> None:
        self.run_dir = run_dir
        self.token = token
        self.quiet = quiet
        self.frames: list[bytes] | None = None
        # T12 simulated companion kill: refuse `test=t12` until this perf_counter time.
        self.t12_refuse_until = 0.0
        self.t12_back_at: float | None = None
        self.t12_down_at: float | None = None
        self.t12_sockets: set = set()
        run_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = run_dir / "peer.log"

    def log(self, msg: str) -> None:
        line = f"{datetime.now(UTC).strftime('%H:%M:%S.%f')[:-3]} {msg}"
        with self.log_path.open("a") as f:
            f.write(line + "\n")
        if not self.quiet:
            print(line, flush=True)

    def append_json(self, name: str, rec: dict) -> None:
        with (self.run_dir / name).open("a") as f:
            f.write(json.dumps(rec) + "\n")

    def authorized(self, request) -> bool:
        if not self.token:
            return True
        q = request.query.get("token")
        h = request.headers.get("Authorization", "")
        return secrets.compare_digest(q or "", self.token) or secrets.compare_digest(h, f"Bearer {self.token}")


def make_app(peer: Peer):
    from aiohttp import WSMsgType, web

    async def healthz(request):
        return web.json_response({"ok": True, "run_dir": str(peer.run_dir)})

    def deny(request):
        peer.log(f"401 from {request.remote} {request.path}")
        return web.json_response({"error": "bad token"}, status=401)

    async def t11_down(request):
        if not peer.authorized(request):
            return deny(request)
        n = min(int(request.query.get("bytes", 8 << 20)), 512 << 20)
        resp = web.StreamResponse(headers={"Content-Type": "application/octet-stream", "Content-Length": str(n)})
        await resp.prepare(request)
        chunk = b"\x5a" * (1 << 16)
        t0 = time.perf_counter()
        left = n
        while left > 0:
            k = min(left, len(chunk))
            await resp.write(chunk[:k])
            left -= k
        await resp.write_eof()
        s = time.perf_counter() - t0
        peer.append_json("t11.jsonl", {"dir": "down", "bytes": n, "secs": round(s, 4),
                                       "mbit_s_peer": round(n * 8 / 1e6 / s, 2) if s else None,
                                       "remote": request.remote})
        peer.log(f"T11 down {n} B in {s:.2f} s")
        return resp

    async def t11_up(request):
        if not peer.authorized(request):
            return deny(request)
        t0 = time.perf_counter()
        n = 0
        async for chunk in request.content.iter_chunked(1 << 16):
            n += len(chunk)
        s = time.perf_counter() - t0
        rec = {"dir": "up", "bytes": n, "secs": round(s, 4),
               "mbit_s_peer": round(n * 8 / 1e6 / s, 2) if s else None, "remote": request.remote}
        peer.append_json("t11.jsonl", rec)
        peer.log(f"T11 up {n} B in {s:.2f} s")
        return web.json_response(rec)

    async def ws_handler(request):
        if not peer.authorized(request):
            return deny(request)
        test = request.query.get("test", "")
        if test == "t12" and time.perf_counter() < peer.t12_refuse_until:
            return web.json_response({"error": "t12 outage (simulated companion kill)"}, status=503)
        ws = web.WebSocketResponse(max_msg_size=8 << 20, heartbeat=None)
        await ws.prepare(request)
        peer.log(f"WS open test={test or '?'} from {request.remote}")
        await ws.send_json({"type": "hello", "test": test, "peer_version": 1, "run_dir": str(peer.run_dir)})
        if test == "t12":
            peer.t12_sockets.add(ws)
            if peer.t12_back_at is not None:
                now = time.perf_counter()
                rec = {"type": "t12.reconnected", "reconnect_ms": round((now - peer.t12_back_at) * 1000, 1),
                       "outage_ms": round((now - (peer.t12_down_at or now)) * 1000, 1),
                       "refused_ms": round((peer.t12_back_at - (peer.t12_down_at or peer.t12_back_at)) * 1000, 1)}
                peer.t12_back_at = peer.t12_down_at = None
                peer.append_json("t12.jsonl", {**rec, "remote": request.remote})
                peer.log(f"T12 reconnected after the outage: {rec['reconnect_ms']} ms after the peer came back")
                await ws.send_json(rec)
        t9 = {"wav": None, "segment": None, "samples": 0, "sumsq": 0.0}
        t13 = {"sent": {}, "echoes": {}, "task": None}

        def t9_close() -> dict | None:
            if t9["wav"] is None:
                return None
            t9["wav"].close()
            n = t9["samples"]
            rms = math.sqrt(t9["sumsq"] / n) / 32768 if n else 0.0
            rec = {"type": "t9.saved", "segment": t9["segment"], "path": t9["path"], "samples": n,
                   "rms_dbfs": round(20 * math.log10(rms), 2) if rms > 1e-6 else -120.0}
            t9["wav"] = None
            peer.append_json("t9.jsonl", {**rec, "rate": t9["rate"], "channels": t9["channels"],
                                          "source": t9["source"], "test": test,
                                          **({"meta": t9["meta"]} if t9.get("meta") else {})})
            peer.log(f"T9 saved {rec['path']} ({n} samples, {rec['rms_dbfs']} dBFS)")
            return rec

        async def t13_send(fps: int, seconds: float) -> None:
            if peer.frames is None:
                peer.frames = await asyncio.get_running_loop().run_in_executor(None, make_t13_frames)
            frames = peer.frames
            total = int(round(fps * seconds))
            t0 = time.perf_counter()
            for i in range(total):
                target = t0 + i / fps
                delay = target - time.perf_counter()
                if delay > 0:
                    await asyncio.sleep(delay)
                if ws.closed:
                    break
                t13["sent"][i] = time.perf_counter()
                await ws.send_bytes(b"\x0d" + struct.pack(">I", i) + frames[i % len(frames)])
            span = time.perf_counter() - t0
            deadline = time.perf_counter() + 2.0  # grace for the last echoes
            while time.perf_counter() < deadline and len(t13["echoes"]) < len(t13["sent"]):
                await asyncio.sleep(0.05)
            res = t13_stats(t13["sent"], t13["echoes"], fps, span)
            res["frame_bytes_mean"] = int(sum(map(len, frames)) / len(frames))
            peer.append_json("t13.jsonl", {**res, "remote": request.remote,
                                           "rtt_ms": {k: round((v[0] - t13["sent"][k]) * 1000, 3)
                                                      for k, v in t13["echoes"].items() if k in t13["sent"]},
                                           "decode_ms": {k: v[1] for k, v in t13["echoes"].items()}})
            peer.log(f"T13 result sent={res['sent']} drop%={res['drop_pct']} "
                     f"lat_p95={res['latency_ms_p95']} rtt_p95={res['rtt_ms_p95']} "
                     f"dec_p95={res['decode_ms_p95']} pass={res['pass']}")
            if not ws.closed:
                await ws.send_json({"type": "t13.result", **res})

        try:
            async for msg in ws:
                if msg.type == WSMsgType.BINARY:
                    if t9["wav"] is not None:
                        data = msg.data
                        t9["wav"].writeframesraw(data)
                        cnt = len(data) // 2
                        t9["samples"] += cnt
                        t9["sumsq"] += sum(v * v for v in struct.unpack(f"<{cnt}h", data[:cnt * 2]))
                    continue
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    m = json.loads(msg.data)
                except ValueError:
                    await ws.send_json({"type": "error", "error": "bad json"})
                    continue
                typ = m.get("type")
                if typ == "t9.start":
                    t9_close()
                    seg = re.sub(r"[^A-Za-z0-9_.-]", "_", str(m.get("segment", "seg")))[:64]
                    path = peer.run_dir / f"t9_{seg}.wav"
                    w = wave.open(str(path), "wb")
                    w.setnchannels(int(m.get("channels", 1)))
                    w.setsampwidth(2)
                    w.setframerate(int(m.get("rate", 16000)))
                    t9.update(wav=w, segment=seg, samples=0, sumsq=0.0, path=str(path.relative_to(ROOT))
                              if path.is_relative_to(ROOT) else str(path), rate=m.get("rate"),
                              channels=m.get("channels"), source=m.get("source"),
                              meta=m.get("meta") if isinstance(m.get("meta"), dict) else None)
                    peer.log(f"T9 start {seg} source={m.get('source')} rate={m.get('rate')} ch={m.get('channels')}")
                elif typ == "t9.end":
                    rec = t9_close()
                    await ws.send_json(rec or {"type": "t9.saved", "segment": m.get("segment"), "path": None, "samples": 0})
                elif typ == "t13.start":
                    fps = max(1, min(60, int(m.get("fps", 15))))
                    seconds = max(0.5, min(600.0, float(m.get("seconds", 60))))
                    peer.log(f"T13 start fps={fps} seconds={seconds}")
                    t13["task"] = asyncio.create_task(t13_send(fps, seconds))
                elif typ == "t13.echo":
                    fid = int(m.get("frame_id", -1))
                    if fid in t13["sent"] and fid not in t13["echoes"]:
                        t13["echoes"][fid] = (time.perf_counter(), float(m.get("recv_to_decoded_ms", 0.0)))
                elif typ == "t11.ping":
                    await ws.send_json({"type": "t11.pong", "seq": m.get("seq")})
                elif typ == "t12.ping":
                    await ws.send_json({"type": "t12.pong", "seq": m.get("seq")})
                elif typ == "t12.drop":
                    down_s = max(0.5, min(60.0, float(m.get("down_s", 5))))
                    now = time.perf_counter()
                    peer.t12_down_at, peer.t12_refuse_until = now, now + down_s
                    peer.t12_back_at = now + down_s
                    peer.append_json("t12.jsonl", {"type": "t12.drop", "down_s": down_s, "soak_s": m.get("soak_s"),
                                                   "pings": m.get("pings"), "remote": request.remote})
                    peer.log(f"T12 drop: closing t12 links, refusing for {down_s} s")
                    for other in list(peer.t12_sockets):
                        await other.close(code=1001, message=b"simulated companion kill")
                    break
                elif typ == "t12.result":
                    peer.append_json("t12.jsonl", {**m, "remote": request.remote})
                elif typ == "bye":
                    break
                else:
                    await ws.send_json({"type": "error", "error": f"unknown type {typ}"})
        finally:
            peer.t12_sockets.discard(ws)
            t9_close()
            task = t13["task"]
            if task is not None and not task.done():
                task.cancel()
            peer.log(f"WS close test={test or '?'}")
        return ws

    app = web.Application(client_max_size=600 << 20)
    app.router.add_get("/healthz", healthz)
    app.router.add_get("/v1/selftest", ws_handler)
    app.router.add_get("/v1/selftest/t11/down", t11_down)
    app.router.add_post("/v1/selftest/t11/up", t11_up)
    return app


def lan_ips() -> list[str]:
    ips = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # no packet is sent
            ips.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except OSError:
        pass
    return ips or ["127.0.0.1"]


async def serve(host: str, port: int, out: Path, token: str | None, ready_file: Path | None,
                quiet: bool, duration: float | None) -> None:
    from aiohttp import web

    run_dir = out / _ts()
    peer = Peer(run_dir, token, quiet=quiet)
    runner = web.AppRunner(make_app(peer), access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    real_port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    ips = lan_ips()
    info = {"port": real_port, "host": host, "token": token, "run_dir": str(run_dir), "ips": ips,
            "peer_urls": [f"ws://{ip}:{real_port}/v1/selftest" for ip in ips], "pid": os.getpid()}
    (run_dir / "peer.json").write_text(json.dumps(info, indent=2))
    latest = out / "peer.json"
    latest.write_text(json.dumps(info, indent=2))
    if ready_file:
        ready_file.write_text(json.dumps(info))
    tok = f" --es token {token}" if token else ""
    peer.log(f"selftest peer listening on {host}:{real_port}; results in {run_dir}")
    if not quiet:
        print(f"\nProvision the glasses (or run tools/bringup.sh, which reads {latest}):\n"
              f"  adb shell am start -n {SELFTEST_PKG}/.SelfTestActivity "
              f"--es peer ws://{ips[0]}:{real_port}/v1/selftest{tok}\n"
              "Do not run the companion at the same time. Ctrl-C to stop.\n", flush=True)
    try:
        if duration:
            await asyncio.sleep(duration)
        else:
            await asyncio.Event().wait()
    finally:
        await runner.cleanup()


def cmd_selftest(argv: list[str]) -> int:
    if "--serve" not in argv:
        return _bringup(["--tier", "g0", *argv] if "--tier" not in argv else argv)
    ap = argparse.ArgumentParser(prog="edith glasses selftest --serve")
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=7400, help="0 = pick a free port (tests)")
    ap.add_argument("--out", type=Path, default=ROOT / "runs" / "bringup")
    ap.add_argument("--token", default=None, help="shared token (default: random; 'none' disables)")
    ap.add_argument("--ready-file", type=Path, default=None, help="write {port,token,...} here once listening")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--duration", type=float, default=None, help="exit after N seconds")
    a = ap.parse_args(argv)
    token = None if (a.token or "").lower() == "none" else (a.token or secrets.token_hex(8))
    try:
        asyncio.run(serve(a.host, a.port, a.out, token, a.ready_file, a.quiet, a.duration))
    except KeyboardInterrupt:
        pass
    return 0


# --------------------------------------------------------------------------------------------
# Gradle, APKs, aapt2


def _gradle_cmd(args: list[str]) -> list[str]:
    g = os.environ.get("EDITH_GRADLE") or str(GLASSES / ("gradlew.bat" if os.name == "nt" else "gradlew"))
    return [g, "--console=plain", *args]


def gradle(args: list[str]) -> int:
    env_home = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if not env_home and not (GLASSES / "local.properties").is_file():
        home = _android_home()
        if home:
            os.environ["ANDROID_HOME"] = str(home)
    try:
        from edith_tools.cli.util import run_retry_429
    except ImportError:  # standalone use before D0
        def run_retry_429(cmd, cwd=None):
            rc = subprocess.call(cmd, cwd=cwd)
            return rc
    return run_retry_429(_gradle_cmd(args), cwd=GLASSES)


def _android_home() -> Path | None:
    try:
        from edith_tools.cli.util import android_home
        return android_home()
    except ImportError:
        for c in (os.environ.get("ANDROID_HOME"), "/opt/android-sdk", "~/Library/Android/sdk", "~/Android/Sdk"):
            if c and Path(c).expanduser().is_dir():
                return Path(c).expanduser()
    return None


def has_rayneo_sdk() -> bool:
    d = GLASSES / "platform-rayneo/libs/m2/com/ffalcon/mercury-sdk/0.2.6"
    return (d / "mercury-sdk-0.2.6.aar").is_file() and (d / "mercury-sdk-0.2.6.pom").is_file()


def selftest_apk(flavor: str = "rayneo") -> Path:
    return GLASSES / f"selftest/build/outputs/apk/{flavor}/debug/selftest-{flavor}-debug.apk"


def hud_apk(flavor: str) -> Path:
    return GLASSES / f"app-android/build/outputs/apk/{flavor}/debug/app-android-{flavor}-debug.apk"


def has_hud_app() -> bool:
    return (GLASSES / "app-android/build.gradle.kts").is_file()


def dex_has_ffalcon(apk: Path) -> bool:
    """True if any classes*.dex in the APK references a `com.ffalcon` type (vendor SDK)."""
    import zipfile

    with zipfile.ZipFile(apk) as z:
        return any(b"Lcom/ffalcon/" in z.read(n) for n in z.namelist()
                   if re.fullmatch(r"classes\d*\.dex", n))


def aapt2() -> Path:
    home = _android_home()
    if home:
        tools = sorted((home / "build-tools").glob("*/aapt2"),
                       key=lambda p: [int(x) if x.isdigit() else 0 for x in p.parent.name.split(".")])
        if tools:
            return tools[-1]
    found = shutil.which("aapt2")
    if found:
        return Path(found)
    raise FileNotFoundError("aapt2 not found (Android SDK build-tools)")


ALLOWED_PERMS = {"android.permission.CAMERA", "android.permission.RECORD_AUDIO",
                 "android.permission.INTERNET", "android.permission.ACCESS_NETWORK_STATE"}


def check_apk(apk: Path, expect_mercury: bool = True) -> list[tuple[str, bool, str]]:
    """aapt2 checks (C106): badging minSdk/landscape; xmltree meta-data, networkSecurityConfig,
    exact permission set (allowing <pkg>.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION), theme parent."""
    a = str(aapt2())
    badging = subprocess.run([a, "dump", "badging", str(apk)], capture_output=True, text=True, check=True).stdout
    xml = subprocess.run([a, "dump", "xmltree", "--file", "AndroidManifest.xml", str(apk)],
                         capture_output=True, text=True, check=True).stdout
    pkg = re.search(r"package: name='([^']+)'", badging)
    pkg_name = pkg.group(1) if pkg else "?"
    min_sdk = re.search(r"^(?:minSdkVersion|sdkVersion):'(\d+)'", badging, re.M)
    target = re.search(r"^targetSdkVersion:'(\d+)'", badging, re.M)
    perms = set(re.findall(r"uses-permission: name='([^']+)'", badging))
    extra = perms - ALLOWED_PERMS - {f"{pkg_name}.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION"}
    # meta-data blocks: name line followed by value line
    meta_true = bool(re.search(
        r'E: meta-data[^\n]*\n(?:\s+A: [^\n]*\n)*?\s+A: [^\n]*:name\([^)]*\)="com\.rayneo\.mercury\.app"[^\n]*\n'
        r'(?:\s+A: [^\n]*\n)*?\s+A: [^\n]*:value\([^)]*\)=(?:true|"true"|\(type 0x12\)0xffffffff)', xml))
    nsc = bool(re.search(r":networkSecurityConfig\([^)]*\)=@", xml))
    orient = re.findall(r":screenOrientation\([^)]*\)=(?:\(type 0x10\))?(\S+)", xml)
    landscape = "android.hardware.screen.landscape" in badging and bool(orient) and all(
        o in ("0", "0x0") for o in orient)
    theme_ok, theme_detail = _theme_parent(a, apk, xml)
    checks = [
        ("badging minSdk 29", bool(min_sdk and min_sdk.group(1) == "29"), f"minSdk={min_sdk.group(1) if min_sdk else None}"),
        ("badging targetSdk 34", bool(target and target.group(1) == "34"), f"targetSdk={target.group(1) if target else None}"),
        ("badging landscape", landscape, f"screenOrientation={orient}"),
        ("xmltree no WRITE_SETTINGS", "android.permission.WRITE_SETTINGS" not in xml, ""),
        ("xmltree networkSecurityConfig", nsc, ""),
        ("permission set exact", not extra and ALLOWED_PERMS <= perms, f"perms={sorted(perms)} extra={sorted(extra)}"),
        ("theme parent AppCompat (dump resources)", theme_ok, theme_detail),
    ]
    checks.insert(3, ("xmltree mercury meta-data=true", meta_true if expect_mercury else True,
                      "com.rayneo.mercury.app" if expect_mercury else "not required"))
    ff = dex_has_ffalcon(apk)
    checks.append(("dex com.ffalcon classes " + ("present (rayneo)" if expect_mercury else "absent (generic)"),
                   ff == expect_mercury, f"com.ffalcon in dex: {ff}"))
    return checks


def _theme_parent(a: str, apk: Path, xml: str) -> tuple[bool, str]:
    m = re.search(r"E: application[^\n]*\n(?:\s+A: [^\n]*\n)*?\s+A: [^\n]*:theme\([^)]*\)=@(0x[0-9a-f]+)", xml)
    if not m:
        return False, "no application theme"
    res = subprocess.run([a, "dump", "resources", str(apk)], capture_output=True, text=True).stdout
    rid = m.group(1).lower()
    # find "resource 0x7f... style/Name" block and its PARENT
    blk = re.search(rf"resource {rid} (style/\S+)[^\n]*\n(.*?)(?=\n\s*resource 0x|\Z)", res, re.S)
    if not blk:
        return False, f"theme {rid} not found in resources"
    parent = re.search(r"PARENT\((?:@?)([^)]+)\)|parent=(\S+)", blk.group(2))
    name = parent and (parent.group(1) or parent.group(2))
    if name and name.startswith("0x"):
        pb = re.search(rf"resource {name.lower()} (style/\S+)", res)
        name = pb.group(1) if pb else name
    ok = bool(name and "Theme.AppCompat" in name)
    return ok, f"{blk.group(1)} parent={name}"


def cmd_check_apk(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="edith glasses check-apk")
    ap.add_argument("apk", type=Path, nargs="?", default=None)
    ap.add_argument("--generic", action="store_true", help="do not require the mercury meta-data")
    a = ap.parse_args(argv)
    apk = a.apk or selftest_apk()
    return _report_checks(apk, not a.generic)


def _report_checks(apk: Path, expect_mercury: bool) -> int:
    if not apk.is_file():
        print(f"check-apk: no such APK {apk}", file=sys.stderr)
        return 1
    bad = 0
    print(f"aapt2 checks for {apk.name} (aapt2 {aapt2().parent.name}):")
    for name, ok, detail in check_apk(apk, expect_mercury):
        bad += not ok
        print(f"  {'ok  ' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))
    return 1 if bad else 0


def cmd_build(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="edith glasses build")
    ap.add_argument("--generic", action="store_true", help="also build the generic selftest flavor")
    a = ap.parse_args(argv)
    tasks = []
    if has_rayneo_sdk():
        tasks.append(":selftest:assembleRayneoDebug")
    else:
        print("glasses build: RayNeo SDK absent (tools/fetch_rayneo_sdk.sh --from <zip>); building generic only")
    if a.generic or not tasks:
        tasks.append(":selftest:assembleGenericDebug")
    if has_hud_app():
        tasks += [":app-android:assembleRayneoDebug"] if has_rayneo_sdk() else []
        tasks += [":app-android:assembleGenericDebug"]
    return gradle(tasks)


def cmd_test(argv: list[str]) -> int:
    rc = cmd_registry(["--check"])
    if rc:
        return rc
    tasks = [":platform-api:test", ":selftest-proto:test", ":input-fsm:test"]
    if (GLASSES / "hud-core/build.gradle.kts").is_file():
        tasks += [":hud-core:allTests", ":hud-session:test"]
    if (GLASSES / "emulator-desktop/build.gradle.kts").is_file():
        tasks.append(":emulator-desktop:test")
    fl = "Rayneo" if has_rayneo_sdk() else "Generic"
    tasks += [f":selftest:test{fl}DebugUnitTest", f":selftest:assemble{fl}Debug"]  # Robolectric sdk 31
    if has_hud_app():
        # JVM + Robolectric tests run once (rayneo when the SDK is present); both APKs are built
        # so the com.ffalcon dex check covers both flavors (D12).
        tasks += [f":app-android:test{fl}DebugUnitTest", ":app-android:assembleGenericDebug"]
        if has_rayneo_sdk():
            tasks.append(":app-android:assembleRayneoDebug")
    rc = gradle(tasks)
    if rc:
        return rc
    apks = [(selftest_apk("rayneo"), True)] if has_rayneo_sdk() else [(selftest_apk("generic"), False)]
    if has_hud_app():
        apks += [(hud_apk("rayneo"), True)] if has_rayneo_sdk() else []
        apks.append((hud_apk("generic"), False))
    if not has_rayneo_sdk():
        print("glasses test: RayNeo SDK absent; aapt2 checks run on the generic APKs only")
    bad = 0
    for apk, mercury in apks:
        bad += _report_checks(apk, mercury)
    return 1 if bad else 0


def cmd_golden(argv: list[str]) -> int:
    if not (GLASSES / "hud-core/build.gradle.kts").is_file():
        print("glasses golden: SKIP — no glasses/hud-core yet (WS-H, D11)")
        return 0
    return gradle(["golden", *argv])


def merge_sums(old: str, entries: dict[str, str]) -> str:
    """SHA256SUMS text: `entries` (name -> sha) replace same-named lines; other lines are kept."""
    keep = {}
    for line in old.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2:
            keep[parts[1].lstrip("*").strip()] = parts[0]
    keep.update(entries)
    order = [SELFTEST_APK_NAME, *HUD_APK_NAMES.values()]
    names = [n for n in order if n in keep] + sorted(n for n in keep if n not in order)
    return "".join(f"{keep[n]}  {n}\n" for n in names)


def archive_previous(dst: Path, src: Path) -> Path | None:
    """Before `src` replaces `dst`, keep the old bytes as dist/archive/<stem>.<sha12>.apk (once)."""
    if not dst.is_file() or not src.is_file() or sha256_file(dst) == sha256_file(src):
        return None
    arch = dst.parent / "archive" / f"{dst.stem}.{sha256_file(dst)[:12]}{dst.suffix}"
    arch.parent.mkdir(parents=True, exist_ok=True)
    if not arch.is_file():
        shutil.copyfile(dst, arch)
    print(f"glasses dist: previous {dst.name} kept as {arch}")
    return arch


def cmd_dist(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="edith glasses dist")
    ap.add_argument("--selftest", action="store_true", help="only the selftest APK (D13a)")
    ap.add_argument("--no-build", action="store_true", help="package already-built APKs")
    ap.add_argument("--rebuild-selftest", action="store_true",
                    help="rebuild only the selftest APK, replacing the one in dist/ (its hash changes; the old one "
                         "moves to dist/archive/); the HUD APKs and their SHA256SUMS lines are left alone")
    ap.add_argument("--out", type=Path, default=ROOT / "dist")
    a = ap.parse_args(argv)
    if not has_rayneo_sdk():
        print("glasses dist: needs the RayNeo SDK: tools/fetch_rayneo_sdk.sh --from <sample zip>", file=sys.stderr)
        return 1
    # The selftest APK already handed to the user (C108) keeps its bytes and hash unless asked.
    keep_selftest = (a.out / SELFTEST_APK_NAME).is_file() and not a.selftest and not a.rebuild_selftest
    wants = [] if keep_selftest else [(selftest_apk("rayneo"), SELFTEST_APK_NAME, ":selftest:assembleRayneoDebug", True)]
    if not (a.selftest or a.rebuild_selftest):
        if has_hud_app():
            for fl in ("rayneo", "generic"):
                wants.append((hud_apk(fl), HUD_APK_NAMES[fl], f":app-android:assemble{fl.capitalize()}Debug",
                              fl == "rayneo"))
        else:
            print("glasses dist: app-android (D12) not present; packaging the selftest APK only")
    if not a.no_build and wants:
        rc = gradle([t for _, _, t, _ in wants])
        if rc:
            return rc
    for src, _, _, mercury in wants:
        if _report_checks(src, expect_mercury=mercury):
            print(f"glasses dist: aapt2 checks failed for {src}", file=sys.stderr)
            return 1
    a.out.mkdir(parents=True, exist_ok=True)
    entries = {}
    for src, name, _, _ in wants:
        dst = a.out / name
        archive_previous(dst, src)
        shutil.copyfile(src, dst)
        entries[name] = sha256_file(dst)
    if keep_selftest:
        entries[SELFTEST_APK_NAME] = sha256_file(a.out / SELFTEST_APK_NAME)
        print(f"glasses dist: kept the existing {SELFTEST_APK_NAME} (--rebuild-selftest to rebuild)")
    sums = a.out / "SHA256SUMS"
    sums.write_text(merge_sums(sums.read_text() if sums.is_file() else "", entries))
    print(f"glasses dist: wrote {sums}:")
    print(sums.read_text(), end="")
    return 0


# --------------------------------------------------------------------------------------------
# Offline voice scoring of the peer's WAVs (T9 card WER, B4, B6; B5 laptop RTF)


def _tokens(text: str, profile: str) -> list[str]:
    try:
        from edith_companion.intent.normalize import normalize
        return list(normalize(text, profile).tokens)  # type: ignore[arg-type]
    except Exception:  # companion not installed, or the normalizer rejected the text
        return re.findall(r"[a-z0-9]+", text.lower())


def wer(ref: list[str], hyp: list[str]) -> float | None:
    """Word error rate = Levenshtein(ref, hyp) / len(ref)."""
    if not ref:
        return None
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return prev[-1] / len(ref)


def _intent_summary(text: str):
    try:
        from edith_companion.intent import Gazetteer, ParseContext, interpret, summarize
        ctx = ParseContext()
        sc = INTENT_FIXTURES / "scenario_fixture.yaml"
        if sc.is_file():
            import yaml
            ctx = ParseContext(gazetteer=Gazetteer.from_scenario(yaml.safe_load(sc.read_text())))
        return summarize(interpret(text, "written", ctx))
    except Exception as e:  # never abort scoring over one parse
        return {"error": f"{type(e).__name__}: {e}"}


def _intent_match(got: dict, want: dict) -> bool:
    keys = ("result", "kind", "verb", "asset_ref")
    return all(got.get(k) == want.get(k) for k in keys if k in want)


def score_voice(run_dir: Path, transcribe) -> dict:
    """Scores every WAV listed in `run_dir/t9.jsonl` whose meta carries `expect_text`.

    `transcribe(path) -> text` is the ASR (Moonshine on the laptop, or a stub in tests). B6 rows
    also get intent accuracy (`expect`); every row gets RTF (B5's laptop baseline).
    """
    rows = [json.loads(line) for line in (run_dir / "t9.jsonl").read_text().splitlines() if line.strip()]
    out, groups = [], {}
    for r in rows:
        meta = r.get("meta") or {}
        want = meta.get("expect_text")
        if not want or not r.get("path"):
            continue
        wav_path = Path(r["path"])
        wav_path = wav_path if wav_path.is_absolute() else ROOT / wav_path
        if not wav_path.is_file():
            wav_path = run_dir / Path(r["path"]).name
        rec = {"segment": r["segment"], "set": meta.get("set", "t9"), "speaker": meta.get("speaker"),
               "env": meta.get("env"), "path": str(r["path"]), "expect_text": want}
        try:
            with wave.open(str(wav_path), "rb") as w:
                audio_s = w.getnframes() / float(w.getframerate() or 16000)
            t0 = time.perf_counter()
            hyp = transcribe(wav_path)
            dt = time.perf_counter() - t0
            rec.update(hyp=hyp, audio_s=round(audio_s, 3), asr_s=round(dt, 3),
                       rtf=round(dt / audio_s, 4) if audio_s else None,
                       wer=_r(wer(_tokens(want, "spoken"), _tokens(hyp, "written"))))
            if meta.get("expect"):
                got = _intent_summary(hyp)
                rec["intent"] = got
                rec["intent_ok"] = _intent_match(got, meta["expect"])
        except Exception as e:
            rec["error"] = f"{type(e).__name__}: {e}"
        out.append(rec)
        groups.setdefault(f"{rec['set']}/{rec['speaker'] or '-'}/{rec['env'] or '-'}", []).append(rec)

    def agg(rs: list[dict]) -> dict:
        ok = [x for x in rs if "error" not in x]
        ws = [x["wer"] for x in ok if x.get("wer") is not None]
        it = [x["intent_ok"] for x in ok if "intent_ok" in x]
        rtf = [x["rtf"] for x in ok if x.get("rtf") is not None]
        return {"n": len(rs), "errors": len(rs) - len(ok), "wer_mean": _r(sum(ws) / len(ws)) if ws else None,
                "intent_acc": _r(sum(it) / len(it)) if it else None, "rtf_p50": _r(_pct(rtf, 50)),
                "rtf_p95": _r(_pct(rtf, 95))}

    return {"schema": "edith.bringup.voice_score/v1", "run_dir": str(run_dir), "rows": out,
            "groups": {k: agg(v) for k, v in sorted(groups.items())}, "all": agg(out),
            "thresholds": {"t9_quiet_wer_max": 0.10}}


def _latest_run_with(name: str) -> Path | None:
    base = ROOT / "runs" / "bringup"
    runs = sorted((p.parent for p in base.glob(f"*/{name}")), key=lambda p: p.name)
    return runs[-1] if runs else None


def cmd_score_voice(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="edith glasses score-voice")
    ap.add_argument("run_dir", type=Path, nargs="?", default=None,
                    help="peer run dir (default: latest runs/bringup/<ts> with t9.jsonl)")
    ap.add_argument("--engine", choices=["moonshine", "none"], default="moonshine",
                    help="none: list what would be scored, without ASR")
    a = ap.parse_args(argv)
    run_dir = a.run_dir or _latest_run_with("t9.jsonl")
    if run_dir is None or not (run_dir / "t9.jsonl").is_file():
        print("score-voice: no t9.jsonl (run the selftest T9/B4/B6 against `selftest --serve` first)",
              file=sys.stderr)
        return 1
    if a.engine == "none":
        def transcribe(_p: Path) -> str:
            return ""
    else:
        try:
            from edith_companion.voice.asr import MoonshineEngine
            eng = MoonshineEngine()
        except Exception as e:
            print(f"score-voice: Moonshine unavailable ({type(e).__name__}: {e}); "
                  "or use --engine none to list what would be scored", file=sys.stderr)
            return 1

        def transcribe(path: Path) -> str:
            with wave.open(str(path), "rb") as w:
                return eng.transcribe(w.readframes(w.getnframes())).text
    res = score_voice(run_dir, transcribe)
    dst = run_dir / "voice_score.json"
    dst.write_text(json.dumps(res, indent=2) + "\n")
    for k, v in res["groups"].items():
        print(f"  {k:32s} n={v['n']:3d} WER={v['wer_mean']} intent={v['intent_acc']} RTF p50={v['rtf_p50']}")
    print(f"score-voice: wrote {dst}")
    return 0


def _bringup(argv: list[str]) -> int:
    return subprocess.call(["bash", str(ROOT / "tools" / "bringup.sh"), *argv], cwd=ROOT)


def cmd_install(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="edith glasses install")
    ap.add_argument("--ip", default=None, help="glasses IP for adb over Wi-Fi (T2)")
    ap.add_argument("--serial", default=None)
    ap.add_argument("--apk", default=None)
    a, rest = ap.parse_known_args(argv)
    args = ["--install-only"]
    if a.ip:
        args += ["--wifi", a.ip]
    if a.serial:
        args += ["--serial", a.serial]
    if a.apk:
        args += ["--apk", a.apk]
    return _bringup(args + rest)


def cmd_pull(argv: list[str]) -> int:
    return _bringup(["--pull-only", *argv])


COMMANDS = {
    "selftest": cmd_selftest, "build": cmd_build, "test": cmd_test, "golden": cmd_golden,
    "dist": cmd_dist, "install": cmd_install, "pull": cmd_pull, "check-apk": cmd_check_apk,
    "registry": cmd_registry, "validate": cmd_validate, "b6-prompts": cmd_b6_prompts,
    "score-voice": cmd_score_voice,
}


def main(argv: list[str]) -> int:
    if argv and argv[0] == "glasses":
        argv = argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if argv else 2
    if argv[0] == "emulator":
        print("glasses emulator: WS-H (D11) — not part of D13a", file=sys.stderr)
        return 2
    fn = COMMANDS.get(argv[0])
    if fn is None:
        print(f"edith glasses: unknown subcommand {argv[0]!r}\n{__doc__}", file=sys.stderr)
        return 2
    return fn(argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
