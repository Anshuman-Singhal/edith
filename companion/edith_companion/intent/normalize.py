"""Normalizer profiles `spoken` and `written` (voice §1, C66, C109).

Both profiles turn an ASR session text into the same canonical token stream that the Lark
grammar reads. Canonical tokens:

- numbers are digit strings in metres (`400`, `1500`, `1.5`); distance units are folded in;
- `drone <n>` callsigns, `<n> o'clock` clocks;
- grids are one token `#<gzd?><digits>` (`#16tck61423705`, `#61423705`);
- teammates are one token `%viking_1_2`;
- gazetteer names and aliases are one token `@<slug>` (`@nai_1`).

A mixed number slot in the spoken profile ("six 1 four") sets `error` instead of guessing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from .lexicon import (
    DIGIT_WORDS,
    HOMOPHONES,
    MIXED_NUMBERS,
    NATO,
    NUMBER_WORDS,
    SCALE_WORDS,
    TEEN_WORDS,
    TENS_WORDS,
    UNIT_K,
    UNIT_M,
)

Profile = Literal["spoken", "written"]
PROFILES: tuple[Profile, ...] = ("spoken", "written")

_NUMERAL = re.compile(r"^\d+(\.\d+)?$")
_PUNCT = re.compile(r"[.,;:!?\"“”()\[\]/]")
_LETTER_DIGIT = re.compile(r"^([a-z]+)(\d+)$")
_NUM_UNIT = re.compile(r"^(\d+(?:\.\d+)?)([a-z]+)$")
_GZD_FULL = re.compile(r"^(\d{1,2}[c-hj-np-x][a-hj-np-z]{2})(\d*)$")
_GZD_ZONE_BAND = re.compile(r"^\d{1,2}[c-hj-np-x]$")
_SLOT_KEYWORDS = {"drone": "callsign", "contact": "contact", "radius": "radius",
                  "altitude": "alt", "standoff": "standoff", "size": "size", "map": "map",
                  "o'clock": "range", "to": "number", "grid": "grid", "off": "alt"}
_HOMOPHONE_AFTER = {"drone", "contact", "radius", "altitude", "standoff", "size"}


class NormalizeError(Exception):
    def __init__(self, reason: str, slot: str):
        super().__init__(f"{reason} ({slot})")
        self.reason = reason
        self.slot = slot


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


@dataclass
class Gazetteer:
    """Named points from the scenario `gazetteer[]` (`name, e, n, area_m?, aliases[]`)."""

    points: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.by_slug: dict[str, dict] = {}
        phrases: dict[tuple[str, ...], str] = {}
        for p in self.points:
            slug = slugify(p["name"])
            self.by_slug[slug] = p
            for phrase in [p["name"], *p.get("aliases", [])]:
                for prof in PROFILES:
                    try:
                        toks = tuple(_pipeline(phrase, prof, None, strict=False))
                    except NormalizeError:
                        continue
                    if toks:
                        phrases.setdefault(toks, slug)
        # longest phrase first
        self.phrases = sorted(phrases.items(), key=lambda kv: -len(kv[0]))

    @classmethod
    def from_scenario(cls, scenario: dict) -> Gazetteer:
        return cls(list(scenario.get("gazetteer") or []))

    def name_of(self, slug: str) -> str:
        return self.by_slug[slug]["name"]

    def apply(self, toks: list[str]) -> list[str]:
        out: list[str] = []
        i = 0
        while i < len(toks):
            for phrase, slug in self.phrases:
                n = len(phrase)
                if tuple(toks[i : i + n]) == phrase:
                    out.append("@" + slug)
                    i += n
                    break
            else:
                out.append(toks[i])
                i += 1
        return out


@dataclass
class Normalized:
    text: str
    tokens: list[str]
    basic: list[str]  # lower-cased, punctuation-stripped tokens (for stop spotting / lexicon)
    profile: Profile
    error: NormalizeError | None = None


# ------------------------------------------------------------------------------------------
def basic_tokens(text: str, profile: Profile) -> list[str]:
    s = text.lower().replace("’", "'").replace("‘", "'")
    if profile == "written":
        s = re.sub(r"\b(\d{1,2}):00\b", r"\1 o'clock", s)  # before stripping ':' (C109)
    s = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", s)  # 1,500 -> 1500
    s = re.sub(r"(?<=\d)\.(?=\d)", "\x00", s)  # protect decimals from the strip
    s = _PUNCT.sub(" ", s).replace("\x00", ".")
    # hyphens: keep digit-digit (teammate 1-2), split everything else
    s = re.sub(r"(?<!\d)-|-(?!\d)", " ", s)
    s = re.sub(r"\s'|'\s|^'|'$", " ", s)
    return s.split()


# words a filler may precede: callsigns, stops and HUD commands (nothing that can confirm)
_AFTER_FILLER = {"drone", "d", "all", "hold", "abort", "stop", "hide", "map", "show", "declutter",
                 "night", "day", "brighter", "dimmer", "status"}
_FILLERS = {"uh", "um", "er", "erm", "you", "hmm", "yeah", "so", "and"}


def _drop_fillers(toks: list[str]) -> list[str]:
    """Drop hesitations (and Moonshine's leading-silence `you`) **only before a callsign, a stop
    or a HUD command**.

    Never before a bare response: "uh confirm" / "you confirm" must stay non-exact, so the
    confirm rule (voice §5) cannot be satisfied by a filler-stripped string.
    """
    i = 0
    while i < len(toks) and toks[i] in _FILLERS:
        i += 1
    if 0 < i < len(toks) and (toks[i] in _AFTER_FILLER
                              or re.fullmatch(r"d\d", toks[i])):
        return toks[i:]
    return toks


def _stop_bigrams(toks: list[str]) -> list[str]:
    """`a board` (Moonshine for "abort") -> `abort`."""
    out: list[str] = []
    i = 0
    while i < len(toks):
        if toks[i] == "a" and i + 1 < len(toks) and toks[i + 1] in ("board", "boart", "bort"):
            out.append("abort")
            i += 2
            continue
        out.append(toks[i])
        i += 1
    return out


def _grid_hyphens(toks: list[str]) -> list[str]:
    """Moonshine writes digit groups with hyphens (`562-971-99`, `1-0-0`): join them, except a
    teammate number right after `viking` (`viking 1-2`)."""
    out: list[str] = []
    for t in toks:
        if re.fullmatch(r"\d+(-\d+)+", t) and not (out and out[-1] == "viking"):
            out.append(t.replace("-", ""))
        else:
            out.append(t)
    return out


def _merge_clock(toks: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(toks):
        t = toks[i]
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        if t in ("o", "a", "of", "oh") and nxt in ("clock", "clocks", "o'clock") and out:
            out.append("o'clock")
            i += 2
            continue
        if t in ("oclock", "o'clock", "o'clocks", "oclocks"):
            out.append("o'clock")
            i += 1
            continue
        out.append(t)
        i += 1
    return out


def _split_tokens(toks: list[str]) -> list[str]:
    out: list[str] = []
    for t in toks:
        m = _NUM_UNIT.match(t)
        if m and (m.group(2) in UNIT_K or m.group(2) in UNIT_M):
            out += [m.group(1), m.group(2)]
            continue
        m = _LETTER_DIGIT.match(t)
        if m:  # i1 -> i 1, d2 -> d 2 (C109)
            out += [m.group(1), m.group(2)]
            continue
        out.append(t)
    return out


def _is_word_num(t: str) -> bool:
    return t in NUMBER_WORDS


def _parse_compound(words: list[str]) -> str | None:
    """English number words -> digit string; None when not a well-formed number."""
    if all(w in DIGIT_WORDS for w in words):
        return "".join(str(DIGIT_WORDS[w]) for w in words)
    if "point" in words:
        i = words.index("point")
        whole = _parse_compound(words[:i]) if i else "0"
        frac = words[i + 1 :]
        if whole is None or not frac or not all(w in DIGIT_WORDS for w in frac):
            return None
        return f"{int(whole)}." + "".join(str(DIGIT_WORDS[w]) for w in frac)
    ws = [w for w in words if w != "and"]
    # "two fifty" / "three twenty five" -> 250 / 325 (colloquial hundreds)
    if len(ws) in (2, 3) and ws[0] in DIGIT_WORDS and ws[1] in TENS_WORDS:
        rest = ws[2:]
        if not rest or (rest[0] in DIGIT_WORDS and DIGIT_WORDS[rest[0]] > 0):
            return str(DIGIT_WORDS[ws[0]] * 100 + TENS_WORDS[ws[1]] + (DIGIT_WORDS[rest[0]] if rest else 0))
    if len(ws) == 2 and ws[0] in DIGIT_WORDS and ws[1] in TEEN_WORDS:
        return str(DIGIT_WORDS[ws[0]] * 100 + TEEN_WORDS[ws[1]])
    total = 0
    cur = 0
    last = None  # last class: unit|teen|tens|hundred|thousand
    for w in ws:
        if w in DIGIT_WORDS:
            if last in ("unit", "teen"):
                return None
            cur += DIGIT_WORDS[w]
            last = "unit"
        elif w in TEEN_WORDS:
            if last in ("unit", "teen", "tens"):
                return None
            cur += TEEN_WORDS[w]
            last = "teen"
        elif w in TENS_WORDS:
            if last in ("unit", "teen", "tens"):
                return None
            cur += TENS_WORDS[w]
            last = "tens"
        elif w == "hundred":
            if last not in ("unit", "teen", "tens") or cur >= 100:
                if cur == 0:
                    cur = 1  # "hundred" alone / "a hundred"
                else:
                    return None
            cur *= 100
            last = "hundred"
        elif w == "thousand":
            if cur == 0:
                cur = 1
            total += cur * 1000
            cur = 0
            last = "thousand"
        else:
            return None
    return str(total + cur)


def _numbers(toks: list[str], profile: Profile, strict: bool) -> list[str]:
    """Convert runs of number words / numerals; fold distance units."""
    out: list[str] = []
    i = 0
    n = len(toks)
    while i < n:
        t = toks[i]
        prev = out[-1] if out else None
        if profile == "written" and prev in _HOMOPHONE_AFTER and t in HOMOPHONES:
            t = HOMOPHONES[t]
        if t == "a" and i + 1 < n and toks[i + 1] in ("hundred", "thousand"):
            t = "one"
        if not (_is_word_num(t) or _NUMERAL.match(t)):
            out.append(t)
            i += 1
            continue
        # collect the run (words, numerals, 'point', 'and' inside compounds)
        run = [t]
        j = i + 1
        while j < n:
            u = toks[j]
            if _is_word_num(u) or _NUMERAL.match(u):
                run.append(u)
            elif u == "point" and j + 1 < n and toks[j + 1] in DIGIT_WORDS:
                run.append(u)
            elif u == "and" and run[-1] in SCALE_WORDS and j + 1 < n and _is_word_num(toks[j + 1]):
                run.append(u)
            else:
                break
            j += 1
        # callsign / teammate slots take exactly one (two) digits
        if prev == "drone":
            run = run[:1]
            j = i + 1
        words = [r for r in run if not _NUMERAL.match(r)]
        nums = [r for r in run if _NUMERAL.match(r)]
        slot = _SLOT_KEYWORDS.get(prev or "", "number")
        if words and nums:
            if profile == "spoken" and strict:
                raise NormalizeError(MIXED_NUMBERS, slot)
            # written: treat each piece separately
            pieces = []
            buf: list[str] = []
            for r in run:
                if _NUMERAL.match(r):
                    if buf:
                        pieces.append(_parse_compound(buf) or " ".join(buf))
                        buf = []
                    pieces.append(r)
                else:
                    buf.append(r)
            if buf:
                pieces.append(_parse_compound(buf) or " ".join(buf))
            vals = pieces
        elif words:
            v = _parse_compound(words)
            if v is None:
                # e.g. "two four hundred": keep the pieces apart, the parser will say again
                vals = [w if w not in DIGIT_WORDS else str(DIGIT_WORDS[w]) for w in words]
            else:
                vals = [v]
        elif profile == "written" and len(nums) >= 2 and all(len(x) == 1 for x in nums):
            vals = ["".join(nums)]  # Moonshine "radius 2 5 0" / "altitude 1 0 0"
        else:
            vals = nums
        # distance unit folding
        unit = toks[j] if j < n else None
        if unit in UNIT_K and len(vals) == 1:
            v = float(vals[0]) * 1000
            vals = [str(int(v)) if v == int(v) else str(v)]
            j += 1
        elif unit in UNIT_M and len(vals) == 1:
            j += 1
        out += vals
        i = j
    return out


def _teammates(toks: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(toks):
        t = toks[i]
        if t == "viking" and i + 1 < len(toks):
            a = toks[i + 1]
            b = toks[i + 2] if i + 2 < len(toks) else None
            m = re.match(r"^(\d)-?(\d)$", a)
            if m:
                out.append(f"%viking_{m.group(1)}_{m.group(2)}")
                i += 2
                continue
            if re.match(r"^\d$", a) and b and re.match(r"^\d$", b):
                out.append(f"%viking_{a}_{b}")
                i += 3
                continue
        out.append(t)
        i += 1
    return out


def _teammate_words(toks: list[str], profile: Profile, strict: bool) -> list[str]:
    """`viking one two` -> `viking 1 2` before the generic number pass merges them."""
    out = list(toks)
    for i, t in enumerate(out):
        if t == "viking":
            for k in (i + 1, i + 2):
                if k < len(out):
                    w = out[k]
                    if profile == "written" and w in HOMOPHONES:
                        w = HOMOPHONES[w]
                    if w in DIGIT_WORDS:
                        out[k] = str(DIGIT_WORDS[w])
                    elif w in TEEN_WORDS and k == i + 1:  # "viking twelve"
                        out[k] = str(TEEN_WORDS[w])
                    else:
                        out[k] = w
            pair = out[i + 1 : i + 3]
            if strict and profile == "spoken" and len(pair) == 2:
                raw = toks[i + 1 : i + 3]
                if any(_NUMERAL.match(r) for r in raw) and any(r in DIGIT_WORDS for r in raw):
                    raise NormalizeError(MIXED_NUMBERS, "teammate")
    return out


def _callsign_alias(toks: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(toks):
        t = toks[i]
        nxt = toks[i + 1] if i + 1 < len(toks) else ""
        prev = out[-1] if out else ""
        if t == "d" and nxt in ("one", "two", "three", "four", "1", "2", "3", "4") and not (
            prev == "grid" or prev in NATO or (len(prev) == 1 and prev.isalpha()) or prev.isdigit()
        ):
            out.append("drone")
            i += 1
            continue
        if t in ("drones", "drone's") and nxt and (nxt in DIGIT_WORDS or nxt.isdigit()):
            out.append("drone")
            i += 1
            continue
        out.append(t)
        i += 1
    return out


def _grid(toks: list[str], profile: Profile, strict: bool) -> list[str]:
    out: list[str] = []
    i = 0
    n = len(toks)
    while i < n:
        t = toks[i]
        starts_gzd = bool(_GZD_FULL.match(t) or _GZD_ZONE_BAND.match(t))
        if t != "grid" and not starts_gzd:
            out.append(t)
            i += 1
            continue
        j = i + 1 if t == "grid" else i
        letters = ""
        zone = ""
        digits: list[str] = []
        while j < n:
            u = toks[j]
            if u in NATO and not digits:
                letters += NATO[u]
            elif re.fullmatch(r"[a-z]{1,3}", u) and not digits and u not in ("my", "the", "at"):
                if u in ("size", "radius", "altitude"):
                    break
                letters += u
            elif m := _GZD_FULL.match(u):
                zone, letters = "", m.group(1)
                if m.group(2):
                    digits.append(m.group(2))
            elif _GZD_ZONE_BAND.match(u) and not digits:
                zone, letters = "", u
            elif re.fullmatch(r"\d+", u):
                if not letters and not digits and len(u) <= 2 and j + 1 < n and (
                    toks[j + 1] in NATO or re.fullmatch(r"[a-z]{1,3}", toks[j + 1])
                ) and toks[j + 1] not in ("size", "radius", "altitude", "my", "the"):
                    zone = u
                else:
                    digits.append(u)
            else:
                break
            j += 1
        if not digits:
            # nothing usable: leave the token for the parser (bare 'grid' -> say again)
            out.append(t)
            i += 1
            continue
        gz = (zone + letters).lower()
        if gz and not re.fullmatch(r"(\d{1,2}[c-hj-np-x])?[a-hj-np-z]{2}", gz):
            gz = "?" + gz
        out.append("#" + gz + "".join(digits))
        i = j
    return out


def _letters(toks: list[str]) -> list[str]:
    out: list[str] = []
    buf: list[str] = []

    def flush():
        if len(buf) >= 2:
            out.append("".join(buf))
        else:
            out.extend(buf)
        buf.clear()

    for t in toks:
        if len(t) == 1 and t.isalpha():
            buf.append(t)
        else:
            flush()
            out.append(t)
    flush()
    return out


def _cardinals(toks: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(toks):
        t = toks[i]
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        if t in ("north", "south") and nxt in ("east", "west"):
            out.append(t + nxt)
            i += 2
            continue
        out.append(t)
        i += 1
    return out


def _canon_words(toks: list[str]) -> list[str]:
    rep = {"takeoff": ["take", "off"], "rtl": ["rtb"],
           # Moonshine inflects verbs ("Drone 1 returned.", "orbits"); every motion verb still
           # goes through the read-back card and an explicit confirm (L1)
           "returned": ["return"], "returns": ["return"], "orbits": ["orbit"],
           "orbited": ["orbit"], "circles": ["circle"], "scouts": ["scout"],
           "searches": ["search"], "scans": ["scan"], "watches": ["watch"], "lands": ["land"],
           "landed": ["land"], "moved": ["move"], "moves": ["move"], "follows": ["follow"],
           "observes": ["observe"], "launches": ["launch"],
           # stop words: spotting a stop liberally is safe (a false stop only removes motion)
           "aborts": ["abort"], "aborted": ["abort"], "aborting": ["abort"], "stops": ["stop"],
           "stopped": ["stop"], "stopping": ["stop"], "holds": ["hold"]}
    out: list[str] = []
    for t in toks:
        out += rep.get(t, [t])
    # "r t b" letters join to "rtb" in _letters
    return out


def _pipeline(text: str, profile: Profile, gaz: Gazetteer | None, strict: bool = True) -> list[str]:
    toks = _stop_bigrams(_drop_fillers(basic_tokens(text, profile)))
    toks = _grid_hyphens(toks)
    toks = _merge_clock(toks)
    toks = _split_tokens(toks)
    toks = _canon_words(toks)
    toks = _callsign_alias(toks)
    toks = _teammate_words(toks, profile, strict)
    toks = _numbers(toks, profile, strict)
    toks = _teammates(toks)
    toks = _grid(toks, profile, strict)
    toks = _letters(toks)
    toks = _cardinals(toks)
    if gaz is not None:
        toks = gaz.apply(toks)
    return toks


def normalize(text: str, profile: Profile = "spoken", gazetteer: Gazetteer | None = None) -> Normalized:
    basic = basic_tokens(text, profile)
    try:
        toks = _pipeline(text, profile, gazetteer)
        err = None
    except NormalizeError as e:
        toks, err = basic, e
    return Normalized(text=" ".join(toks), tokens=toks, basic=basic, profile=profile, error=err)


__all__ = ["Gazetteer", "NormalizeError", "Normalized", "PROFILES", "Profile", "normalize", "slugify"]
