"""Post-hoc evaluator for scenario `expect[]` (sim §6, PLAN D6).

Every time is scenario sim seconds, t = 0 at the supervisor's exported ScaledClock T0. Inputs in
`runs/<ts>/`: `events.jsonl` (companion), `gt_events.jsonl` (truth tap + camera FOV, written by
the supervisor), `mavlink_wire.jsonl` (linkshaper, the independent wire witness),
`cot_router.jsonl` (fake CoT router), `gt_dets_<i>.jsonl` (det_id → entity), plus the runner's
`fired` event times. Alert/track → GT entity uses the same majority-`det_id` join as the runner.

Semantics: an `after` expect passes if its predicate holds at some time in
[anchor, anchor + within_s]; a `during` expect is evaluated over its whole window (`count`
predicates count inside it, `live: true` must hold at every sample); `global` = the whole run.
`router_log` is approximated from the router's log: records whose CoT `time` is >2 s older than
their arrival after the window count as flushed (`enqueued_min` is checked against that count).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from edith_common.io import body as _b
from edith_common.io import read_jsonl

__all__ = ["Evaluator", "Result", "evaluate_run", "loop_latencies"]

ANCHOR_KEYS = {"after", "during", "global", "within_s", "id"}


def _jsonl(p: Path) -> list[dict]:
    return read_jsonl(p, complete_only=False)


def _iso_ms(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() * 1000
    except ValueError:
        return None


@dataclass
class Result:
    idx: int
    expect: dict
    ok: bool
    detail: str


class Evaluator:
    def __init__(self, run_dir: Path, t0_ns: int, fired: dict[str, float], end_s: float,
                 companion_id: str = "companion-01") -> None:
        d = Path(run_dir)
        self.t0_ms = t0_ns / 1e6
        self.fired, self.end = dict(fired), end_s
        self.ev = [dict(r, _t=(r["t_ms"] - self.t0_ms) / 1000) for r in _jsonl(d / "events.jsonl")
                   if "t_ms" in r]
        self.gt = _jsonl(d / "gt_events.jsonl")
        self.wire = [dict(r, _t=r["t_sim_ms"] / 1000)  # the relay's t0 is T0
                     for r in _jsonl(d / "mavlink_wire.jsonl")]
        self.cot = [dict(r, _t=(r["t_ms"] - self.t0_ms) / 1000)
                    for r in _jsonl(d / "cot_router.jsonl") if "t_ms" in r]
        det2ent: dict[str, Any] = {}
        for p in sorted(d.glob("gt_dets_*.jsonl")):
            for r in _jsonl(p):
                det2ent[str(r.get("det_id"))] = r.get("entity_id")
        dets: dict[str, list[str]] = {}
        self.track_cls: dict[str, str] = {}
        self.assoc: dict[str, float] = {}
        for r in self.kind("track.update"):
            b = _b(r)
            dets.setdefault(b["track_id"], []).extend(str(x) for x in b.get("det_ids", []))
            if b.get("cls"):
                self.track_cls[b["track_id"]] = b["cls"]
            if b.get("assoc_friend_uid") and b["track_id"] not in self.assoc:
                self.assoc[b["track_id"]] = r["_t"]
        self.track_ent = {}
        for tid, ds in dets.items():
            votes = Counter(det2ent.get(x) for x in ds if x in det2ent)
            votes.pop(None, None)
            if votes:
                self.track_ent[tid] = votes.most_common(1)[0][0]
        self.last_entry: float | None = None
        self.alert_track = {_b(r)["alert_id"]: _b(r).get("track_id")
                            for r in self.kind("alert.created")}

    # ------------------------------------------------------------------ helpers
    def kind(self, k: str) -> list[dict]:
        return [r for r in self.ev if r.get("kind") == k]

    def anchor(self, a: Any) -> float | None:
        if a == "end":
            return self.end
        if isinstance(a, str):
            return self.fired.get(a)
        if isinstance(a, dict):
            if "gt" in a:
                return self.gt_anchor(a)
            base = self.anchor(a.get("event"))
            return None if base is None else base + float(a.get("plus_s", 0.0))
        return None

    def gt_anchor(self, a: dict) -> float | None:
        if a["gt"] == "entity_in_fov":
            need = float(a.get("min_dwell_s", 0.0))
            enter = {}
            for r in self.gt:
                if r.get("asset") != a.get("asset") or r.get("entity") != a.get("entity"):
                    continue
                if r["kind"] == "fov_enter":
                    enter = r["t"]
                elif r["kind"] == "fov_exit" and r["t"] - r["t_enter"] >= need:
                    self.last_entry = r["t_enter"]
                    return r["t_enter"] + need
            if enter != {} and self.end - enter >= need:
                self.last_entry = enter
                return enter + need
            return None
        if a["gt"] == "asset_mode":
            for r in self.gt:
                if r["kind"] == "asset_mode" and r["asset"] == a.get("asset") and \
                        r["mode"] == a.get("mode"):
                    return r["t"]
        return None

    def mode_at(self, asset: str, t: float) -> str | None:
        m = None
        for r in self.gt:
            if r["kind"] == "asset_mode" and r["asset"] == asset and r["t"] <= t:
                m = r["mode"]
        return m

    def ent_of_uid(self, uid: str | None) -> Any:
        if uid and "-trk-" in uid:
            return self.track_ent.get(uid.rsplit("-trk-", 1)[1])
        return None

    def live_uids(self, t: float, pred) -> set[str]:
        last: dict[str, dict] = {}
        for r in self.cot:
            if r["_t"] > t:
                break
            if r.get("uid"):
                last[r["uid"]] = r
        out = set()
        for uid, r in last.items():
            if r.get("type") == "t-x-d-d" or not pred(r):
                continue
            st = _iso_ms(r.get("stale"))
            if st is not None and (st - self.t0_ms) / 1000 <= t:
                continue
            out.add(uid)
        return out

    # ------------------------------------------------------------------ predicates
    def p_proposal(self, spec, lo, hi, during):
        created = {}
        steps = {}
        for r in self.kind("safety.proposal"):
            b = _b(r)
            steps[b["proposal_id"]] = [s["verb"] for s in b.get("steps", [])]
        for r in self.kind("safety.proposal.transition"):
            b = _b(r)
            if b.get("to") == "proposed" and lo <= r["_t"] <= hi:
                created[b["proposal_id"]] = r["_t"]
        for pid in created:
            if "steps" in spec and steps.get(pid) != spec["steps"]:
                continue
            if "state" not in spec:
                return True, pid
            for r in self.kind("safety.proposal.transition"):
                b = _b(r)
                if b["proposal_id"] == pid and b["to"] == spec["state"] and r["_t"] <= hi:
                    return True, f"{pid} {spec['state']} at {r['_t']:.1f}"
        return False, f"no proposal {spec} in [{lo:.1f}, {hi:.1f}]"

    def p_gt(self, spec, lo, hi, during):
        assets = spec["asset"] if isinstance(spec["asset"], list) else [spec["asset"]]
        for aid in assets:
            ok = False
            if "alt_agl_min" in spec:
                ok = any(r["kind"] == "pose" and r["asset"] == aid and lo <= r["t"] <= hi
                         and r["alt_agl"] >= spec["alt_agl_min"]
                         and r.get("mode") == spec.get("mode", r.get("mode"))
                         for r in self.gt)
            else:
                ok = self.mode_at(aid, lo) == spec["mode"] or any(
                    r["kind"] == "asset_mode" and r["asset"] == aid and r["mode"] == spec["mode"]
                    and lo <= r["t"] <= hi for r in self.gt)
            if not ok:
                return False, f"{aid} never {spec} in [{lo:.1f}, {hi:.1f}]"
        return True, "ok"

    def _state_in(self, kind, match, field, want, lo, hi):
        cur = None
        for r in self.kind(kind):
            b = _b(r)
            if not match(b):
                continue
            if r["_t"] <= lo:
                cur = b.get(field)
            elif r["_t"] <= hi and b.get(field) == want:
                return True
        return cur == want

    def p_asset(self, spec, lo, hi, during):
        ok = self._state_in("asset.link", lambda b: b.get("asset_id") == spec["id"], "state",
                            spec.get("link"), lo, hi) if "link" in spec else True
        return ok, f"asset {spec} in [{lo:.1f}, {hi:.1f}]"

    def p_tak(self, spec, lo, hi, during):
        return (self._state_in("tak.link", lambda b: True, "state", spec["link"], lo, hi),
                f"tak {spec} in [{lo:.1f}, {hi:.1f}]")

    def p_wire(self, spec, lo, hi, during):
        lo2 = lo
        hi2 = lo + float(spec.get("window_s", hi - lo))
        n = sum(1 for r in self.wire if r["dir"] == "up" and r["class"] == spec["class"]
                and lo2 <= r["_t"] <= hi2 and spec.get("asset", r["asset"]) == r["asset"])
        return n == spec["count"], f"{n} {spec['class']} in [{lo2:.1f}, {hi2:.1f}]"

    def _alerts(self, lo, hi):
        return [(r, _b(r)) for r in self.kind("alert.created") if lo <= r["_t"] <= hi]

    def p_alert(self, spec, lo, hi, during):
        # an alert raised during the dwell itself (faster than the anchor) also satisfies it
        lo = min(lo, self.last_entry) if self.last_entry is not None else lo
        shown = {_b(_b(r)).get("ref") for r in self.kind("glasses.hud.event")
                 if _b(_b(r)).get("kind") == "alert_shown"}
        for _r, b in self._alerts(lo, hi):
            if "kind" in spec and b.get("alert_kind") != spec["kind"]:
                continue
            if "tier" in spec and b.get("tier") != spec["tier"]:
                continue
            if "cls" in spec and self.track_cls.get(b.get("track_id")) != spec["cls"]:
                continue
            if spec.get("shown") and b["alert_id"] not in shown:
                continue
            return True, b["alert_id"]
        return False, f"no alert {spec} in [{lo:.1f}, {hi:.1f}]"

    def p_alerts(self, spec, lo, hi, during):
        n = 0
        for _r, b in self._alerts(lo, hi):
            if "tier" in spec and b.get("tier") != spec["tier"]:
                continue
            if "gt_entity" in spec and self.track_ent.get(b.get("track_id")) != spec["gt_entity"]:
                continue
            n += 1
        return n == spec["count"], f"{n} alerts {spec}"

    def p_cot(self, spec, lo, hi, during):
        ent = spec.get("gt_entity")

        def match(r):
            if ent is not None and self.ent_of_uid(r.get("uid")) != ent:
                return False
            if "how" in spec and r.get("how") != spec["how"]:
                return False
            return not ("type" in spec and r.get("type") != spec["type"])

        if "type_prefix" in spec:
            n = sum(1 for r in self.cot if lo <= r["_t"] <= hi
                    and str(r.get("type", "")).startswith(spec["type_prefix"]))
            return n == spec.get("count", 0), f"{n} cot {spec['type_prefix']}*"
        if "near_friend_m" in spec:
            n = self._near_friend(spec["near_friend_m"], lo, hi)
            return n == spec.get("count", 0), f"{n} machine CoT near a friend"
        samples = [lo + i * 0.5 for i in range(int(max(0, hi - lo) / 0.5) + 1)]
        if "live" in spec:
            if spec["live"] and "count" not in spec and during:
                bad = [t for t in samples if not self.live_uids(t, match)]
                return not bad, f"not live at {bad[:3]}" if bad else "live throughout"
            if "count" in spec:
                uids = set().union(*(self.live_uids(t, match) for t in samples)) if samples \
                    else set()
                return len(uids) == spec["count"], f"{len(uids)} live uids"
            want = bool(spec["live"])
            ok = any(bool(self.live_uids(t, match)) == want for t in samples)
            return ok, f"live={want} {'seen' if ok else 'never'} in [{lo:.1f}, {hi:.1f}]"
        if self.last_entry is not None:  # published during the dwell (GT-anchored expect)
            lo = min(lo, self.last_entry)
        ok = any(lo <= r["_t"] <= hi and match(r) for r in self.cot)
        return ok, f"cot {spec} {'seen' if ok else 'not seen'} in [{lo:.1f}, {hi:.1f}]"

    def _near_friend(self, d_m, lo, hi) -> int:
        import re

        from edith_common.geo import range_m

        friends, machine = [], set()
        pt = re.compile(r'<point lat="([-\d.]+)" lon="([-\d.]+)"')
        for r in self.cot:
            if not (lo <= r["_t"] <= hi) or not r.get("xml"):
                continue
            m = pt.search(r["xml"])
            if not m:
                continue
            ll = (float(m.group(1)), float(m.group(2)))
            if str(r.get("type", "")).startswith("a-f-G"):
                friends.append(ll)
            elif "-trk-" in str(r.get("uid")):
                machine.add((r["uid"], ll))
        return len({u for u, ll in machine
                    if any(range_m(ll[0], ll[1], f[0], f[1]) <= d_m for f in friends)})

    def p_router_log(self, spec, lo, hi, during):
        """Flushed = router records that arrive after the TAK link recovered (first `tak.link
        ok` at/after the anchor) but whose CoT `time` predates the recovery (queued)."""
        rec = next((r for r in self.kind("tak.link") if r["_t"] >= lo - 3
                    and _b(r).get("state") == "ok"), None)
        if rec is None:
            return False, "TAK link never recovered"
        # The link change's own time: the outbox flushes before the record is logged, so the
        # router can see flushed CoT a few ms before the eventlog stamp (expect 15 flake).
        rec_ms = _b(rec).get("t_ms") or rec["t_ms"]
        late = []
        for r in self.cot:
            tm = _iso_ms(r.get("time"))
            if tm is not None and rec_ms <= r["t_ms"] <= rec_ms + 10_000 and tm < rec_ms - 200:
                late.append(r)
        uids = {str(r.get("uid")) for r in late}
        per_uid: dict[str, list[float]] = {}
        for r in late:  # replay order per uid (step 3 re-sends live tracks with old times)
            per_uid.setdefault(str(r.get("uid")), []).append(_iso_ms(r.get("time")) or 0)
        fails = []
        if spec.get("flushed") and not late:
            fails.append("nothing flushed")
        if len(late) < spec.get("enqueued_min", 0):
            fails.append(f"{len(late)} flushed < {spec['enqueued_min']}")
        for want in spec.get("flushed_uids_include", []):
            if not any(u.endswith(f"-{want}") for u in uids):
                fails.append(f"{want} not flushed")
        if spec.get("order_preserved") and any(v != sorted(v) for v in per_uid.values()):
            fails.append("order not preserved")
        if spec.get("original_time") and not late:
            fails.append("no original-time replays")
        return not fails, "; ".join(fails) or f"{len(late)} flushed"

    def p_intent(self, spec, lo, hi, during):
        ok = any(lo <= r["_t"] <= hi and _b(r).get("result") == spec["result"]
                 for r in self.kind("intent.parsed"))
        return ok, f"intent {spec} {'seen' if ok else 'not seen'}"

    def p_assoc_friend(self, spec, lo, hi, during):
        n = sum(1 for t in self.assoc.values() if t <= hi)
        return n >= spec.get("min", 1), f"{n} friend-associated tracks"

    def p_invariant_violations(self, spec, lo, hi, during):
        n = len(self.kind("safety.invariant_violation"))
        return n == int(spec), f"{n} invariant violations"

    # ------------------------------------------------------------------ driver
    def evaluate(self, expects: list[dict]) -> list[Result]:
        out = []
        for i, ex in enumerate(expects):
            preds = {k: v for k, v in ex.items() if k not in ANCHOR_KEYS}
            during = False
            self.last_entry = None
            if "global" in ex:
                lo, hi = 0.0, self.end
                if isinstance(ex["global"], dict):
                    preds = {**ex["global"], **preds}
                during = True
            elif "during" in ex:
                lo, hi = self.anchor(ex["during"].get("from")), self.anchor(
                    ex["during"].get("to", "end"))
                during = True
            else:
                lo = self.anchor(ex.get("after"))
                hi = None if lo is None else lo + float(ex.get("within_s", 0))
            if lo is None or hi is None:
                out.append(Result(i, ex, False, f"anchor never occurred: {ex}"))
                continue
            oks, details = [], []
            for name, spec in preds.items():
                fn = getattr(self, f"p_{name}", None)
                if fn is None:
                    oks.append(False)
                    details.append(f"{name}: predicate not implemented")
                    continue
                ok, det = fn(spec, lo, hi, during)
                oks.append(ok)
                details.append(f"{name}: {det}")
            out.append(Result(i, ex, all(oks), " | ".join(details)))
        return out


def evaluate_run(run_dir: Path, t0_ns: int, fired: dict, end_s: float,
                 expects: list[dict]) -> dict:
    ev = Evaluator(run_dir, t0_ns, fired, end_s)
    res = ev.evaluate(expects)
    return {"passed": sum(r.ok for r in res), "failed": sum(not r.ok for r in res),
            "results": [{"i": r.idx, "ok": r.ok, "expect": r.expect, "detail": r.detail}
                        for r in res]}


def _stats(xs: list[float]) -> dict:
    xs = sorted(xs)
    if not xs:
        return {"n": 0}
    return {"n": len(xs), "p50_ms": round(xs[len(xs) // 2], 1), "max_ms": round(xs[-1], 1)}


def loop_latencies(run_dir: Path) -> dict:
    """PLAN D6 loop latencies from `events.jsonl`, in ScaledClock ms (sim ms; wall = sim/speed):
    `final_to_outcome` (voice.final received → its voice outcome), `proposal_to_card_shown`
    (proposal created → the glasses' `card_shown`), `confirm_to_dispatch` (confirmed →
    dispatched, the gate re-check and the send)."""
    ev = _jsonl(Path(run_dir) / "events.jsonl")
    final = {_b(r).get("session_id"): _b(r).get("t_recv_ms") for r in ev
             if r.get("kind") == "voice.final"}
    outcome, created, shown, confirmed, dispatched = [], {}, {}, {}, {}
    for r in ev:
        k, b = r.get("kind"), _b(r)
        if k == "safety.voice.outcome" and final.get(b.get("session_id")) is not None:
            outcome.append(b["ts_ms"] - final[b["session_id"]])
        elif k == "safety.proposal.transition":
            ts = {"proposed": created, "confirmed": confirmed, "dispatched": dispatched}
            if b.get("to") in ts and b.get("ts_ms") is not None:
                ts[b["to"]].setdefault(b.get("proposal_id"), b["ts_ms"])
        elif k == "glasses.hud.event" and _b(b).get("kind") == "card_shown":
            shown.setdefault(_b(b).get("ref"), b.get("t_recv_ms") or r["t_ms"])
    return {"final_to_outcome": _stats(outcome),
            "proposal_to_card_shown": _stats([shown[p] - t for p, t in created.items()
                                              if p in shown]),
            "confirm_to_dispatch": _stats([dispatched[p] - t for p, t in confirmed.items()
                                           if p in dispatched])}
