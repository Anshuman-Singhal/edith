"""Lark Earley parser for grammar v2 plus stop spotting and the rejected lexicon (voice §2–§3).

`interpret(text, profile, ctx)` is the one entry point: session text in, `CommandIntent` out.
Order (C49, C109): normalize -> grammar -> stop (grammar, then spotting) -> rejected lexicon ->
mixed numbers -> semantic slot checks.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from functools import cache
from importlib import resources
from typing import Any

from edith_common.geo import SCENARIO_ORIGIN
from edith_common.models import CommandIntent
from lark import Lark, Token, Transformer, Tree
from lark.exceptions import LarkError

from .lexicon import (
    CARDINALS,
    DIGIT_WORDS,
    FOLLOW_FRIENDLY_ONLY,
    STOP_WORDS,
    UNSUPPORTED,
    rejected_hit,
)
from .normalize import Gazetteer, Normalized, Profile, normalize

N_ASSETS = 4
RADIUS_RANGE = (30, 300)
ALT_RANGE = (30, 120)
STANDOFF_MIN = 30
MAP_RANGES = {250, 500, 1000, 2000}
# Spotting-only confusables of stop words seen in the D4 Moonshine captures ("Drone 3 Abortion",
# "search aboard", "Researcher Board"). A missed stop is the bad error; a false stop is harmless (L1).
SPOT_INFLECTIONS = {"aborts", "aborted", "aborting", "stops", "stopped", "stopping", "holds",
                    "aboard", "abortion", "abord", "board"}


@dataclass
class ParseContext:
    gazetteer: Gazetteer = field(default_factory=Gazetteer)
    default_gzd: str = "16TCK"  # preloaded GZD + 100 km square of the site (voice §2)
    heading_snapshot_deg: float | None = None
    operator_pos: tuple[float, float] | None = None


@cache
def _lark() -> Lark:
    src = resources.files(__package__).joinpath("grammar.lark").read_text()
    return Lark(src, parser="earley", lexer="basic", start="start")


class SayAgain(Exception):
    def __init__(self, slot: str):
        super().__init__(slot)
        self.slot = slot


def _num(tok: Token | str) -> float:
    v = float(str(tok))
    return int(v) if v == int(v) else v


class _Build(Transformer):
    """Tree -> partial `parsed` dict."""

    def __init__(self, ctx: ParseContext):
        super().__init__()
        self.ctx = ctx

    # --- leaves
    def callsign(self, c):
        n = str(c[0])
        if not n.isdigit() or not 1 <= int(n) <= N_ASSETS:
            raise SayAgain("callsign")
        return f"drone{int(n)}"

    def distance(self, c):
        return _num(c[0])

    def me(self, _):
        return {"kind": "self"}

    def self(self, _):
        return {"kind": "self"}

    def teammate(self, c):
        _, a, b = str(c[0]).split("_")
        return {"kind": "teammate", "uid": f"VIKING {a}-{b}"}

    def clock_range(self, c):
        h = str(c[0])
        if not h.isdigit() or not 1 <= int(h) <= 12:
            raise SayAgain("clock")
        rng = c[1]
        if not 0 < rng <= 5000:
            raise SayAgain("range")
        return {"kind": "clock_range", "clock": int(h), "range_m": rng}

    def grid(self, c):
        raw = str(c[0])
        body = raw[1:] if raw.startswith("#") else raw
        if "?" in body or "." in body:
            raise SayAgain("grid")
        i = 0
        while i < len(body) and not body[i:].isdigit():
            i += 1
        gzd, digits = body[:i].upper(), body[i:]
        if len(digits) not in (4, 6, 8, 10):
            raise SayAgain("grid")  # odd or out-of-range digit count (C109: 7 digits)
        if not gzd:
            gzd = self.ctx.default_gzd
        elif len(gzd) == 2:  # square only
            gzd = self.ctx.default_gzd[:-2] + gzd
        return {"kind": "grid", "mgrs": gzd + digits}

    def named(self, c):
        slug = str(c[0])[1:]
        return {"kind": "named", "name": self.ctx.gazetteer.name_of(slug)}

    def relative(self, c):
        dist, card, named = c
        return {
            "kind": "relative",
            "name": self.ctx.gazetteer.name_of(str(named)[1:]),
            "offset": {"dir": CARDINALS[str(card)], "dist_m": dist},
        }

    def size_mod(self, c):
        return ("size_m", c[0])

    def area(self, c):
        tgt = dict(c[0])
        if len(c) > 1:
            tgt["size_m"] = c[1][1]
        return tgt

    def contact_alias(self, c):
        return {"kind": "track", "track_alias": f"contact {int(_num(c[0]))}"}

    def contact_cls(self, c):
        return {"kind": "track", "track_alias": f"the {c[0]}"}

    def radius_mod(self, c):
        return ("radius_m", c[0])

    def alt_mod(self, c):
        return ("alt_agl_m", c[0])

    def standoff_mod(self, c):
        return ("standoff_m", c[0])

    def orbit_mods(self, c):
        out: dict[str, Any] = {}
        for k, v in c:
            if k in out:
                raise SayAgain(k)
            out[k] = v
        return out

    # --- verbs
    def _verb(self, verb, c):
        target = None
        params: dict[str, Any] = {}
        for x in c:
            if isinstance(x, dict) and "kind" in x:
                target = x
            elif isinstance(x, dict):
                params.update(x)
            elif isinstance(x, tuple):
                params[x[0]] = x[1]
            elif isinstance(x, int | float):
                params["alt_agl_m"] = x  # takeoff "to <distance>"
        return {"verb": verb, "target": target, "params": params}

    def takeoff(self, c):
        return self._verb("takeoff", c)

    def goto(self, c):
        return self._verb("goto", c)

    def orbit(self, c):
        return self._verb("orbit", c)

    def observe(self, c):
        return self._verb("observe", c)

    def search(self, c):
        return self._verb("search", c)

    def follow(self, c):
        return self._verb("follow", c)

    def follow_contact(self, c):
        return {"verb": "follow", "rejected": FOLLOW_FRIENDLY_ONLY}

    def rtl(self, c):
        return {"verb": "rtl", "target": None, "params": {}}

    def land(self, c):
        return {"verb": "land", "target": None, "params": {}}

    def command(self, c):
        asset, vp = c
        return {"kind": "command", "asset_ref": asset, **vp}

    # --- stops
    def scope_all(self, _):
        return "all"

    def scope_asset(self, c):
        return c[0]

    def safety_stop(self, c):
        scope = next((x for x in c if isinstance(x, str) and not isinstance(x, Token)), "all")
        return {"kind": "safety_stop", "asset_ref": scope, "stop_via": "grammar", "verb": "hold"}

    # --- responses / query / hud
    def _resp(verb):  # noqa: N805
        return lambda self, c: {"kind": "response", "verb": verb}

    r_confirm = _resp("confirm")
    r_cancel = _resp("cancel")
    r_watch = _resp("watch")
    r_mark = _resp("mark")
    r_dismiss = _resp("dismiss")
    r_say_again = _resp("say_again")
    r_details = _resp("details")

    def query(self, c):
        return {"kind": "query", "verb": "status", "asset_ref": c[0] if c else None}

    def _hud(verb):  # noqa: N805
        return lambda self, c: {"kind": "hud", "verb": verb}

    def h_show(self, c):
        return {"kind": "hud", "verb": "show", "asset_ref": c[0]}

    h_hide_feed = _hud("hide_feed")
    h_declutter = _hud("declutter")
    h_night = _hud("night_mode")
    h_day = _hud("day_mode")
    h_brighter = _hud("brighter")
    h_dimmer = _hud("dimmer")

    def h_map(self, c):
        r = _num(c[0])
        if r not in MAP_RANGES:
            raise SayAgain("map")
        return {"kind": "hud", "verb": f"map_{int(r)}"}

    def start(self, c):
        return c[0]


def _check_params(p: dict) -> None:
    params = p.get("params") or {}
    r = params.get("radius_m")
    if r is not None and not RADIUS_RANGE[0] <= r <= RADIUS_RANGE[1]:
        raise SayAgain("radius")
    a = params.get("alt_agl_m")
    if a is not None and not ALT_RANGE[0] <= a <= ALT_RANGE[1]:
        raise SayAgain("alt")
    s = params.get("standoff_m")
    if s is not None and s < STANDOFF_MIN:
        raise SayAgain("standoff")
    t = p.get("target") or {}
    if t.get("size_m") is not None and not 50 <= t["size_m"] <= 1000:
        raise SayAgain("size")


def _spot_scope(norm: Normalized, idx_stop: int, toks: list[str]) -> str:
    """Scope of a spotted stop: nearest callsign before the stop word, else all."""
    for i in range(idx_stop - 1, 0, -1):
        if toks[i - 1] == "drone":
            n = toks[i]
            n = str(DIGIT_WORDS[n]) if n in DIGIT_WORDS else n
            if n.isdigit() and 1 <= int(n) <= N_ASSETS:
                return f"drone{int(n)}"
    return "all"


def parse_tokens(norm: Normalized, ctx: ParseContext) -> dict:
    """Return {result, parsed?, reason?} for a normalized utterance."""
    toks = norm.tokens
    parsed = None
    say_again = None
    if norm.error is None and toks:
        try:
            tree = _lark().parse(norm.text)
            parsed = _Build(ctx).transform(tree)
        except SayAgain as e:
            say_again = e.slot
        except LarkError as e:
            orig = getattr(e, "orig_exc", None)
            if isinstance(orig, SayAgain):
                say_again = orig.slot
            parsed = None
    if parsed and parsed["kind"] == "safety_stop":
        return {"result": "ok", "parsed": parsed}
    # stop token spotting (before the rejected lexicon, C109)
    for src in (toks, norm.basic):
        for i, t in enumerate(src):
            if t in STOP_WORDS or t in SPOT_INFLECTIONS:
                scope = _spot_scope(norm, i, src)
                return {
                    "result": "ok",
                    "parsed": {"kind": "safety_stop", "asset_ref": scope, "stop_via": "spotting",
                               "verb": "hold"},
                }
    if rejected_hit(" ".join(norm.basic)):
        return {"result": "rejected", "reason": UNSUPPORTED}
    if norm.error is not None:
        return {"result": "rejected", "reason": norm.error.reason, "slot": norm.error.slot}
    if say_again:
        return {"result": "say_again", "reason": f"say_again:{say_again}", "slot": say_again}
    if parsed is None:
        return {"result": "say_again", "reason": "say_again:utterance" if toks else "say_again:empty",
                "slot": "utterance" if toks else "empty"}
    if parsed.get("rejected"):
        return {"result": "rejected", "reason": parsed["rejected"], "parsed": None}
    try:
        _check_params(parsed)
    except SayAgain as e:
        return {"result": "say_again", "reason": f"say_again:{e.slot}", "slot": e.slot}
    return {"result": "ok", "parsed": parsed}


def _slots(parsed: dict | None, norm: Normalized, say_again_slot: str | None) -> list[dict]:
    """Slot list; a grammar parse has no confidence, so conf is 1.0 (no threshold, voice §5)."""
    slots = []
    if say_again_slot:
        slots.append({"name": say_again_slot, "raw_tokens": norm.tokens, "value": None, "conf": 0.0})
    if not parsed:
        return slots
    if parsed.get("asset_ref"):
        slots.append({"name": "callsign", "raw_tokens": [], "value": parsed["asset_ref"], "conf": 1.0})
    if parsed.get("verb"):
        slots.append({"name": "verb", "raw_tokens": [], "value": parsed["verb"], "conf": 1.0})
    if parsed.get("target"):
        slots.append({"name": "target", "raw_tokens": [], "value": parsed["target"], "conf": 1.0})
    for k, v in (parsed.get("params") or {}).items():
        slots.append({"name": k, "raw_tokens": [], "value": v, "conf": 1.0})
    return slots


def interpret(
    text: str,
    profile: Profile = "spoken",
    ctx: ParseContext | None = None,
    *,
    session_id: str | None = None,
    engine: str = "text",
    asr_conf: float | None = None,
    model_sha: str | None = None,
) -> CommandIntent:
    """Session text (all ASR lines of one press, joined) -> CommandIntent."""
    ctx = ctx or ParseContext()
    norm = normalize(text, profile, ctx.gazetteer)
    out = parse_tokens(norm, ctx)
    parsed = out.get("parsed") if out["result"] == "ok" else None
    if parsed is not None:
        parsed = {k: v for k, v in parsed.items() if k != "rejected" and v is not None}
        parsed.setdefault("params", {})
    # The schema requires `parsed`; for say_again/rejected it is a bare placeholder and
    # consumers must read `result` first (nullable `parsed` requested in docs/requests/c.md).
    placeholder = {"kind": "command", "params": {}}
    op = ctx.operator_pos or (SCENARIO_ORIGIN.lat, SCENARIO_ORIGIN.lon)
    return CommandIntent.model_validate(dict(
        intent_id=str(uuid.uuid4()),
        session_id=session_id or str(uuid.uuid4()),
        utterance={"text": text, "asr_conf": asr_conf, "nbest": [], "engine": engine,
                   "model_sha": model_sha or "", "norm_profile": profile},
        heading_snapshot_deg=(ctx.heading_snapshot_deg or 0.0) % 360.0,
        operator_pos={"lat": op[0], "lon": op[1]},
        parsed=parsed if parsed is not None else placeholder,
        slots=_slots(parsed, norm, out.get("slot") if out["result"] == "say_again" else None),
        parser={"method": "grammar", "conf": 1.0},
        result=out["result"],
        reject_reason=out.get("reason"),
    ))


def summarize(intent: CommandIntent) -> dict:
    """Compact, comparable view of an intent (used by fixtures)."""
    d: dict[str, Any] = {"result": intent.result}
    if intent.result == "say_again":
        d["slot"] = (intent.reject_reason or "say_again:").split(":", 1)[1]
        return d
    if intent.result == "rejected":
        d["reason"] = intent.reject_reason
        return d
    p = intent.parsed.model_dump(exclude_none=True)
    for k in ("kind", "verb", "asset_ref", "stop_via"):
        if k in p:
            d[k] = p[k]
    if p.get("target"):
        d["target"] = p["target"]
    if p.get("params"):
        d["params"] = p["params"]
    return d


def tree_of(text: str, profile: Profile = "spoken", ctx: ParseContext | None = None) -> Tree:
    ctx = ctx or ParseContext()
    return _lark().parse(normalize(text, profile, ctx.gazetteer).text)
