"""Word lists shared by the normalizer and parser (voice §1–§3)."""

from __future__ import annotations

import re

STOP_WORDS = frozenset({"hold", "abort", "stop"})

# voice §3 (C66): all 19 entries. Matching also catches simple inflections (attacking, fired, ...).
REJECTED_LEXICON: tuple[str, ...] = (
    "attack", "engage", "fire", "drop", "strike", "shoot", "target", "designate", "lase",
    "paint", "neutralize", "destroy", "kill", "eliminate", "hit", "take out", "cleared hot",
    "call for fire", "splash",
)
UNSUPPORTED = "Unsupported command"
FOLLOW_FRIENDLY_ONLY = "Follow is for friendly positions only"
MIXED_NUMBERS = "Mixed number styles"

_INFLECT = {
    "attack": r"attack(s|ed|ing)?",
    "engage": r"engag(e|es|ed|ing)",
    "fire": r"(fire|fires|fired|firing)",
    "drop": r"drop(s|ped|ping)?",
    "strike": r"(strike|strikes|striking|struck)",
    "shoot": r"(shoot|shoots|shooting|shot)",
    "target": r"target(s|ed|ing)?",
    "designate": r"designat(e|es|ed|ing)",
    "lase": r"(lase|lases|lased|lasing)",
    "paint": r"paint(s|ed|ing)?",
    "neutralize": r"neutrali[sz](e|es|ed|ing)",
    "destroy": r"destroy(s|ed|ing)?",
    "kill": r"kill(s|ed|ing)?",
    "eliminate": r"eliminat(e|es|ed|ing)",
    "hit": r"hit(s|ting)?",
    "take out": r"(take|takes|taking|took) out",
    "cleared hot": r"clear(ed)? hot",
    "call for fire": r"call (for|4) fire",
    "splash": r"splash(es|ed|ing)?",
}
_REJECT_RE = re.compile(r"(?<![a-z0-9'])(" + "|".join(_INFLECT[w] for w in REJECTED_LEXICON) + r")(?![a-z0-9'])")


def rejected_hit(text: str) -> str | None:
    """Return the matched rejected-lexicon phrase in lower-cased, space-joined text, if any."""
    m = _REJECT_RE.search(text)
    return m.group(0) if m else None


DIGIT_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "niner": 9, "fife": 5, "tree": 3,
}
TEEN_WORDS = {
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
TENS_WORDS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90,
}
SCALE_WORDS = {"hundred": 100, "thousand": 1000}
NUMBER_WORDS = set(DIGIT_WORDS) | set(TEEN_WORDS) | set(TENS_WORDS) | set(SCALE_WORDS)

# Written-profile homophones, applied only in callsign and number slots (voice §1).
HOMOPHONES = {"to": "2", "too": "2", "for": "4", "won": "1", "ate": "8"}

UNIT_K = {"k", "km", "kilometer", "kilometers", "kilometre", "kilometres", "klick", "klicks",
          "klik", "kliks", "click", "clicks"}
UNIT_M = {"m", "meter", "meters", "metre", "metres"}

NATO = {
    "alpha": "a", "alfa": "a", "bravo": "b", "charlie": "c", "delta": "d", "echo": "e",
    "foxtrot": "f", "golf": "g", "hotel": "h", "india": "i", "juliet": "j", "juliett": "j",
    "kilo": "k", "lima": "l", "mike": "m", "november": "n", "oscar": "o", "papa": "p",
    "quebec": "q", "romeo": "r", "sierra": "s", "tango": "t", "uniform": "u", "victor": "v",
    "whiskey": "w", "whisky": "w", "xray": "x", "yankee": "y", "zulu": "z",
}

CARDINALS = {
    "north": "N", "northeast": "NE", "east": "E", "southeast": "SE", "south": "S",
    "southwest": "SW", "west": "W", "northwest": "NW",
}
CARDINAL_DEG = {"N": 0, "NE": 45, "E": 90, "SE": 135, "S": 180, "SW": 225, "W": 270, "NW": 315}
