"""Capture Moonshine fixtures for D4 (voice §4, C66, C109).

Synthesizes spoken-form command phrases with Kokoro TTS (`kokoro-onnx`, model files from the
official kokoro-onnx GitHub release, pinned in `companion/tests/intent/capture.lock.yaml`), runs
Moonshine (`moonshine-voice==0.1.6`, `small-streaming-en`) on the clean audio, and writes the
transcripts as committed text fixtures:

    uv run python -m edith_tools.capture_asr            # writes moonshine_captured.jsonl

Each row keeps the true label. A capture the ASR garbles is relabelled with its true outcome
on that transcript (e.g. say_again) and counted; a garble that would become a *different
confident command* is flagged `confident_wrong` so a human looks at it. Audio is never kept.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "companion" / "tests" / "intent" / "fixtures"
LOCK = ROOT / "companion" / "tests" / "intent" / "capture.lock.yaml"
MODELS = ROOT / "models" / "voice"


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_models(lock: dict, fetch: bool) -> dict[str, Path]:
    out = {}
    MODELS.mkdir(parents=True, exist_ok=True)
    for key, ent in lock["kokoro"]["files"].items():
        p = MODELS / ent["name"]
        if not p.exists():
            if not fetch:
                raise SystemExit(f"missing {p}; rerun with --fetch")
            print(f"fetching {ent['url']}", file=sys.stderr)
            urllib.request.urlretrieve(ent["url"], p)
        got = sha256(p)
        if got != ent["sha256"]:
            raise SystemExit(f"sha256 mismatch for {p}: {got}")
        out[key] = p
    return out


def resample(x: np.ndarray, sr: int, to: int = 16000) -> np.ndarray:
    x = np.asarray(x, dtype=np.float32)
    n = int(len(x) * to / sr)
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


def phrases(n: int) -> list[dict]:
    """Deterministic subset of the spoken synthetic fixtures, all families represented."""
    rows = [json.loads(line) for line in (FIX / "synthetic.jsonl").read_text().splitlines()]
    rows = [r for r in rows if r["profile"] == "spoken" and r["text"]]
    fam: dict[str, list[dict]] = {}
    for r in rows:
        fam.setdefault(r["id"].split("-")[0], []).append(r)
    quota = {"cmd": 0.62, "stop": 0.06, "spot": 0.05, "rej": 0.1, "fol": 0.01, "mix": 0.0,
             "sa": 0.06, "resp": 0.04, "hud": 0.04, "qry": 0.02}
    out: list[dict] = []
    for f, q in quota.items():
        pool = fam.get(f, [])
        k = min(len(pool), max(1, round(q * n)) if q else 0)
        step = max(1, len(pool) // max(k, 1))
        out += pool[::step][:k]
    return out[:n]


def label(asr: str, truth: dict, engine: str, ctx) -> dict:
    from edith_companion.intent import interpret, summarize

    got = summarize(interpret(asr, "written", ctx, engine=engine))
    row = {"orig_expect": truth, "relabelled": got != truth, "expect": got}
    if got != truth and got["result"] == "ok" and got.get("kind") in ("command", "hud", "query"):
        row["confident_wrong"] = True
    return row


def relabel(out: Path) -> int:
    sys.path.insert(0, str(FIX.parent))
    from intent_fixtures import parse_ctx  # noqa: E402

    ctx = parse_ctx()
    rows = [json.loads(x) for x in out.read_text().splitlines() if x.strip()]
    for r in rows:
        r.pop("confident_wrong", None)
        r.update(label(r["asr_text"], r["orig_expect"], r["engine"], ctx))
    out.write_text("".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in rows))
    report(rows, out)
    return 0


def report(rows: list[dict], out: Path) -> None:
    rel = [r for r in rows if r["relabelled"]]
    cw = [r for r in rows if r.get("confident_wrong")]
    print(f"{len(rows)} captures in {out}; relabelled {len(rel)}; confident_wrong {len(cw)}")
    for r in rel:
        print(f"  RELABEL {r['tts_text']!r} -> {r['asr_text']!r}: {r['expect']}"
              + ("  [CONFIDENT-WRONG]" if r.get("confident_wrong") else ""))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--n", type=int, default=60, help="phrases per voice")
    ap.add_argument("--voices", default="af_heart,am_michael,bf_emma")
    ap.add_argument("--out", type=Path, default=FIX / "moonshine_captured.jsonl")
    ap.add_argument("--fetch", action="store_true", help="download missing Kokoro files")
    ap.add_argument("--relabel", action="store_true",
                    help="recompute labels from the committed transcripts (no TTS/ASR)")
    a = ap.parse_args(argv)
    if a.relabel:
        return relabel(a.out)

    lock = yaml.safe_load(LOCK.read_text())
    files = ensure_models(lock, a.fetch)
    import moonshine_voice as mv
    from kokoro_onnx import Kokoro

    sys.path.insert(0, str(FIX.parent))
    from intent_fixtures import parse_ctx  # noqa: E402

    tts = Kokoro(str(files["model"]), str(files["voices"]))
    path, arch = mv.get_model_for_language("en", mv.ModelArch.SMALL_STREAMING)
    model_sha = hashlib.sha256(
        b"".join(sha256(p).encode() for p in sorted(Path(path).iterdir()) if p.is_file())
    ).hexdigest()[:16]
    tr = mv.Transcriber(path, arch)
    engine = f"moonshine-voice-{lock['moonshine']['version']}/{lock['moonshine']['model']}"
    ctx = parse_ctx()
    rows: list[dict] = []
    t0 = time.time()
    fh = a.out.open("w")
    for voice in a.voices.split(","):
        for ph in phrases(a.n):
            audio, sr = tts.create(ph["text"], voice=voice, speed=1.0, lang="en-us")
            pcm = np.concatenate([np.zeros(4000, np.float32), resample(audio, sr),
                                  np.zeros(2400, np.float32)])
            res = tr.transcribe_without_streaming(list(pcm), 16000)
            asr = " ".join(line.text.strip() for line in res.lines).strip()  # joined session text (C101)
            row = {"id": f"cap-{voice}-{ph['id']}", "tts_text": ph["text"], "voice": voice,
                   "asr_text": asr, "engine": engine, "model_sha": model_sha,
                   **label(asr, ph["expect"], engine, ctx)}
            rows.append(row)
            fh.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")
            fh.flush()
            print(f"{len(rows):4d} {voice:10s} {ph['text']!r} -> {asr!r}{'  RELABEL' if row['relabelled'] else ''}",
                  file=sys.stderr)
    fh.close()
    print(f"captured in {time.time() - t0:.0f} s")
    report(rows, a.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
