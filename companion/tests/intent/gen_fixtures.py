"""Generate the synthetic intent fixtures (D4): `uv run python companion/tests/intent/gen_fixtures.py`.

Writes `fixtures/synthetic.jsonl`: one `{id, profile, text, expect}` per line. The verbalizer
here is independent of the normalizer (voice §6): it renders a structured command as a
`spoken` (sherpa/Vosk style, number words) or `written` (Moonshine style, numerals and
punctuation) utterance, and the expected summary is built from the structure, never by
running the parser. Deterministic (seeded).
"""

from __future__ import annotations

import json
import random
from pathlib import Path

HERE = Path(__file__).parent
OUT = HERE / "fixtures" / "synthetic.jsonl"

DIG = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
TEENS = ["ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
         "eighteen", "nineteen"]
TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
REJECT = ["attack", "engage", "fire", "drop", "strike", "shoot", "target", "designate", "lase",
          "paint", "neutralize", "destroy", "kill", "eliminate", "hit", "take out", "cleared hot",
          "call for fire", "splash"]
CARD = {"N": "north", "NE": "north east", "E": "east", "SE": "south east", "S": "south",
        "SW": "south west", "W": "west", "NW": "north west"}
NAMED = {"NAI 1": (["n a i one", "nai one", "N A I one"], ["NAI 1", "N.A.I. 1", "and i1", "NAI-1"]),
         "NAI 2": (["n a i two", "nai two"], ["NAI 2", "and i2", "NAI two"]),
         "CP 3": (["checkpoint three", "c p three"], ["CP 3", "checkpoint 3", "CP3"])}
TEAMMATES = {"VIKING 1-2": (["viking one two"], ["Viking 1-2", "Viking 12", "viking 1 2"]),
             "VIKING 1-3": (["viking one three"], ["Viking 1-3", "Viking 13"])}


def words_std(n: int) -> str:
    """Cardinal number in words: 150 -> 'one hundred fifty'."""
    if n < 10:
        return DIG[n]
    if n < 20:
        return TEENS[n - 10]
    if n < 100:
        return TENS[n // 10] + ("" if n % 10 == 0 else " " + DIG[n % 10])
    if n < 1000:
        rest = n % 100
        return DIG[n // 100] + " hundred" + ("" if rest == 0 else " " + words_std(rest))
    rest = n % 1000
    return words_std(n // 1000) + " thousand" + ("" if rest == 0 else " " + words_std(rest))


def words_digits(s: str, niner: bool = False) -> str:
    return " ".join(("niner" if (c == "9" and niner) else DIG[int(c)]) for c in s)


def spoken_number(n: int, r: random.Random, unit_ok: bool = True) -> str:
    styles = ["std"]
    if 100 <= n < 1000:
        styles += ["digits"]
        if n % 100 and n % 100 >= 20 and (n % 100) % 10 == 0:
            styles += ["colloq"]  # two fifty
    if n >= 1000 and n % 100 == 0:
        styles += ["k"]
        if n < 10000 and n % 1000:
            styles += ["teenhundred"]
    if 10 <= n < 100:
        styles += ["digits"]
    st = r.choice(styles)
    if st == "digits":
        txt = words_digits(str(n), niner=r.random() < 0.3)
    elif st == "colloq":
        txt = DIG[n // 100] + " " + TENS[(n % 100) // 10]
    elif st == "k":
        k = n / 1000
        txt = (words_std(int(k)) if k == int(k) else
               f"{words_std(int(k))} point {DIG[int(round((k - int(k)) * 10))]}") + " " + r.choice(
            ["k", "klicks" if k > 1 else "klick", "kilometers" if k != 1 else "kilometer"])
        return txt
    elif st == "teenhundred":
        txt = words_std(n // 100) + " hundred"
    else:
        txt = words_std(n)
    if unit_ok and r.random() < 0.25:
        txt += " meters"
    return txt


def written_number(n: int, r: random.Random, unit_ok: bool = True) -> str:
    if n >= 1000 and n % 100 == 0 and r.random() < 0.6:
        k = n / 1000
        ks = str(int(k)) if k == int(k) else f"{k:.1f}"
        return ks + r.choice(["k", " km", " K", "km"])
    txt = f"{n:,}" if n >= 1000 and r.random() < 0.5 else str(n)
    if unit_ok and r.random() < 0.3:
        txt += r.choice([" meters", "m", " m", " metres"])
    return txt


class Gen:
    def __init__(self, seed: int = 20261126):
        self.r = random.Random(seed)
        self.rows: list[dict] = []

    def add(self, profile: str, text: str, expect: dict, tag: str) -> None:
        self.rows.append({"id": f"{tag}-{len(self.rows):04d}", "profile": profile, "text": text,
                          "expect": expect})

    # --- pieces --------------------------------------------------------------------------
    def callsign(self, n: int, prof: str) -> str:
        r = self.r
        if prof == "spoken":
            return f"drone {DIG[n]}"
        return r.choice([f"Drone {n}", f"drone {n}", f"Drone {n},", f"D{n}"] + (
            ["Drone to", "drone too"] if n == 2 else ["Drone for"] if n == 4 else []))

    def target(self, prof: str, verb: str) -> tuple[str, dict]:
        r = self.r
        kinds = ["named", "self", "clock", "grid", "relative", "teammate"]
        if verb == "search":
            kinds = ["named", "grid"]
        if verb == "observe":
            kinds += ["contact", "contact"]
        k = r.choice(kinds)
        sp = prof == "spoken"
        if k == "named":
            name = r.choice(list(NAMED))
            return r.choice(NAMED[name][0 if sp else 1]), {"kind": "named", "name": name}
        if k == "self":
            return "my position", {"kind": "self"}
        if k == "teammate":
            uid = r.choice(list(TEAMMATES))
            return r.choice(TEAMMATES[uid][0 if sp else 1]), {"kind": "teammate", "uid": uid}
        if k == "clock":
            h = r.randint(1, 12)
            rng = r.choice([100, 150, 200, 250, 300, 350, 400, 450, 500, 600, 750, 800, 1000,
                            1200, 1500, 2000])
            if sp:
                hs = words_std(h) + " o'clock"
                txt = f"{hs} {spoken_number(rng, r)}"
            else:
                hs = r.choice([f"{h} o'clock", f"{h}:00", f"{h}, a clock", f"{h} oclock",
                               f"{h} o'clock,"])
                txt = f"{hs} {written_number(rng, r)}"
            return txt, {"kind": "clock_range", "clock": h, "range_m": rng}
        if k == "grid":
            nd = r.choice([4, 6, 8, 8, 8, 10])
            half = nd // 2
            e = str(r.randint(10**(half - 1), 10**half - 1)) if half > 1 else str(r.randint(1, 9))
            n_ = str(r.randint(0, 10**half - 1)).zfill(half)
            e = e.zfill(half)
            digits = e + n_
            gzd = r.random() < 0.3
            if sp:
                pre = ""
                if gzd:
                    pre = r.choice(["one six tango charlie kilo ", "sixteen tango charlie kilo "])
                txt = ("grid " if r.random() < 0.85 or gzd else "") + pre + words_digits(
                    digits, niner=r.random() < 0.3)
            else:
                pre = r.choice(["16T CK ", "16TCK ", "16 T C K "]) if gzd else ""
                split = r.choice(["half", "one", "none"])
                body = (f"{digits[:half]} {digits[half:]}" if split == "half" else
                        f"{digits[0]} {digits[1:]}" if split == "one" else digits)
                txt = r.choice(["Grid ", "grid ", "grid, "]) + pre + body
            return txt, {"kind": "grid", "mgrs": "16TCK" + digits}
        if k == "relative":
            d = r.choice([100, 200, 250, 300, 500, 1000])
            card = r.choice(list(CARD))
            name = r.choice(list(NAMED))
            if sp:
                txt = f"{spoken_number(d, r)} {CARD[card]} of {r.choice(NAMED[name][0])}"
            else:
                c = CARD[card] if r.random() < 0.5 else CARD[card].replace(" ", "-")
                txt = f"{written_number(d, r)} {c} of {r.choice(NAMED[name][1])}"
            return txt, {"kind": "relative", "name": name, "offset": {"dir": card, "dist_m": d}}
        # contact
        if r.random() < 0.7:
            c = r.randint(1, 12)
            txt = f"contact {words_std(c) if sp else c}"
            return txt, {"kind": "track", "track_alias": f"contact {c}"}
        cls = r.choice(["vehicle", "person"])
        return f"the {cls}", {"kind": "track", "track_alias": f"the {cls}"}

    def num(self, n: int, prof: str, unit_ok: bool = True) -> str:
        return spoken_number(n, self.r, unit_ok) if prof == "spoken" else written_number(n, self.r, unit_ok)

    def command(self, prof: str) -> None:
        r = self.r
        n = r.randint(1, 4)
        verb = r.choice(["goto", "orbit", "orbit", "observe", "observe", "search", "search",
                         "follow", "takeoff", "rtl", "land"])
        cs = self.callsign(n, prof)
        exp: dict = {"result": "ok", "kind": "command", "verb": verb, "asset_ref": f"drone{n}"}
        params: dict = {}
        parts: list[str] = [cs]
        sep = ", " if prof == "written" and r.random() < 0.3 else " "
        if verb == "takeoff":
            parts.append(r.choice(["take off", "launch"] + (["takeoff", "take-off"] if prof == "written" else [])))
            if r.random() < 0.5:
                a = r.choice([40, 50, 60, 80, 100])
                parts.append("to " + self.num(a, prof))
                params["alt_agl_m"] = a
        elif verb == "rtl":
            parts.append(r.choice(["return", "return home", "come home"] + (["r t b"] if prof == "spoken" else ["RTB"])))
        elif verb == "land":
            parts.append("land")
        elif verb == "follow":
            parts.append("follow")
            if r.random() < 0.4:
                parts.append("me")
                exp["target"] = {"kind": "self"}
            else:
                uid = r.choice(list(TEAMMATES))
                parts.append(r.choice(TEAMMATES[uid][0 if prof == "spoken" else 1]))
                exp["target"] = {"kind": "teammate", "uid": uid}
            if r.random() < 0.4:
                s = r.choice([30, 40, 50, 75, 100])
                parts.append("standoff " + self.num(s, prof))
                params["standoff_m"] = s
        else:
            vw = {"goto": ["go to", "move to"], "orbit": ["orbit", "circle"],
                  "observe": ["watch", "overwatch", "observe", "look at"],
                  "search": ["search", "scout", "scan"]}[verb]
            parts.append(r.choice(vw) if prof == "spoken" else r.choice(vw).capitalize() if r.random() < 0.4 else r.choice(vw))
            txt, tgt = self.target(prof, verb)
            parts.append(txt)
            exp["target"] = tgt
            if verb == "search" and tgt["kind"] == "grid" and r.random() < 0.4:
                s = r.choice([200, 300, 400, 500])
                parts.append("size " + self.num(s, prof))
                exp["target"]["size_m"] = s
            if verb in ("orbit", "observe") and r.random() < 0.5:
                rad = r.choice([30, 50, 75, 100, 150, 200, 250, 300])
                parts.append(("Radius " if prof == "written" and r.random() < 0.5 else "radius ")
                             + self.num(rad, prof))
                params["radius_m"] = rad
            if r.random() < 0.35:
                a = r.choice([30, 40, 50, 60, 80, 100, 120])
                parts.append("altitude " + self.num(a, prof))
                params["alt_agl_m"] = a
        if params:
            exp["params"] = params
        text = sep.join(parts) if sep == " " else parts[0] + " " + ", ".join(parts[1:])
        if prof == "written" and r.random() < 0.7:
            text += "."
        self.add(prof, text, exp, "cmd")

    # --- non-command families -----------------------------------------------------------
    def stops(self) -> None:
        r = self.r
        grammar = [("abort abort", "all"), ("stop, stop", "all"), ("all stop", "all"),
                   ("all drones hold", "all"), ("all assets stop", "all"), ("hold", "all"),
                   ("stop", "all"), ("abort", "all"), ("hold hold hold", "all"),
                   ("all hold position", "all"), ("Stop. Stop.", "all"), ("Abort!", "all")]
        for n in range(1, 5):
            grammar += [(f"drone {DIG[n]} hold position", f"drone{n}"), (f"drone {DIG[n]} hold", f"drone{n}"),
                        (f"drone {DIG[n]} abort", f"drone{n}"), (f"Drone {n}, stop.", f"drone{n}"),
                        (f"D{n} hold position.", f"drone{n}"), (f"drone {DIG[n]} stop stop", f"drone{n}")]
        for t, scope in grammar:
            prof = "written" if any(c.isdigit() for c in t) or t[0].isupper() else r.choice(["spoken", "written"])
            self.add(prof, t, {"result": "ok", "kind": "safety_stop", "verb": "hold", "asset_ref": scope,
                               "stop_via": "grammar"}, "stop")
        spotting = [("abort, don't fire", "all"), ("drone two orbit two o'clock abort", "drone2"),
                    ("drone two orbit uh abort", "drone2"), ("drone one go to um stop", "drone1"),
                    ("stop firing", "all"), ("hold up wait", "all"), ("drone three hold altitude", "drone3"),
                    ("drone two orbit abort abort", "drone2"), ("Drone 2 orbit, abort.", "drone2"),
                    ("abort drone one", "all"), ("drone one scout nai one stop", "drone1"),
                    ("drone four search abort", "drone4"), ("abort, cease fire", "all"),
                    ("drone two attack, abort", "drone2"), ("please stop now", "all"),
                    ("drone one drone two hold", "drone2")]
        for t, scope in spotting:
            prof = "written" if t[0].isupper() else "spoken"
            self.add(prof, t, {"result": "ok", "kind": "safety_stop", "verb": "hold", "asset_ref": scope,
                               "stop_via": "spotting"}, "spot")

    def rejects(self) -> None:
        tpl_sp = ["drone one {w} the vehicle", "{w}", "drone two {w} contact three",
                  "drone three {w} grid six one four two three seven zero five"]
        tpl_wr = ["Drone 1 {w} the vehicle.", "{W}.", "Drone 2, {w} contact 3."]
        for w in REJECT:
            for t in tpl_sp:
                self.add("spoken", t.format(w=w), {"result": "rejected", "reason": "Unsupported command"}, "rej")
            for t in tpl_wr:
                self.add("written", t.format(w=w, W=w.capitalize()),
                         {"result": "rejected", "reason": "Unsupported command"}, "rej")
        for t in ["drone one follow contact two", "drone two follow the vehicle",
                  "drone three follow contact seven radius one hundred"]:
            self.add("spoken", t, {"result": "rejected", "reason": "Follow is for friendly positions only"}, "fol")
        self.add("written", "Drone 1 follow contact 2.",
                 {"result": "rejected", "reason": "Follow is for friendly positions only"}, "fol")
        mixed = ["drone two orbit grid six 1 four two three seven zero five", "drone one orbit two o'clock 4 hundred",
                 "drone two overwatch my position radius one 5 zero", "drone 1 orbit two o'clock four hundred altitude 6 zero",
                 "drone three go to grid 6 one four two", "drone one follow viking 1 two"]
        for t in mixed:
            self.add("spoken", t, {"result": "rejected", "reason": "Mixed number styles"}, "mix")

    def say_agains(self) -> None:
        cases = [
            ("spoken", "drone two orbit grid six one four two three seven zero", "grid"),
            ("spoken", "drone one orbit grid six one four two three", "grid"),
            ("spoken", "drone one go to grid one two three", "grid"),
            ("written", "Drone 2 orbit grid 6142370.", "grid"),
            ("written", "Drone 1 orbit grid 614 2370", "grid"),
            ("spoken", "drone five orbit nai one", "callsign"),
            ("spoken", "drone nine land", "callsign"),
            ("written", "Drone 7 land.", "callsign"),
            ("spoken", "drone two orbit thirteen o'clock four hundred", "clock"),
            ("spoken", "drone two orbit nai one radius four hundred", "radius"),
            ("spoken", "drone two orbit nai one radius twenty", "radius"),
            ("spoken", "drone one search nai two altitude one fifty", "alt"),
            ("written", "Drone 1 go to NAI 2 altitude 200.", "alt"),
            ("spoken", "drone one go to nai two altitude twenty", "alt"),
            ("spoken", "drone one follow me standoff ten", "standoff"),
            ("spoken", "map three hundred", "map"),
            ("spoken", "drone two orbit nai one radius one hundred radius fifty", "radius_m"),
        ]
        for prof, t, slot in cases:
            self.add(prof, t, {"result": "say_again", "slot": slot}, "sa")
        for t in ["repeat", "repeat that", "repeat last", "drone two repeat", "Repeat.", "uh",
                  "drone two orbit", "drone one go to the store", "orbit nai one", "confirmed",
                  "yes", "okay", "roger", "drone one take off now please", "drone two orbit two o'clock",
                  "drone one orbit contact three", "status report on everything", ""]:
            slot = "empty" if not t else "utterance"
            self.add("written" if t[:1].isupper() else "spoken", t, {"result": "say_again", "slot": slot}, "sa")

    def responses(self) -> None:
        resp = [("confirm", "confirm"), ("cancel", "cancel"), ("watch", "watch"), ("mark", "mark"),
                ("dismiss", "dismiss"), ("say again", "say_again"), ("details", "details")]
        for t, v in resp:
            self.add("spoken", t, {"result": "ok", "kind": "response", "verb": v}, "resp")
            self.add("written", t.capitalize() + ".", {"result": "ok", "kind": "response", "verb": v}, "resp")
        hud = [("hide feed", "hide_feed", None, None), ("declutter", "declutter", None, None),
               ("night mode", "night_mode", None, None), ("day mode", "day_mode", None, None),
               ("brighter", "brighter", None, None), ("dimmer", "dimmer", None, None)]
        for t, v, _, _ in hud:
            self.add("spoken", t, {"result": "ok", "kind": "hud", "verb": v}, "hud")
            self.add("written", t.capitalize() + ".", {"result": "ok", "kind": "hud", "verb": v}, "hud")
        for sp, wr, m in [("map two fifty", "Map 250.", 250), ("map five hundred", "Map 500", 500),
                          ("map one k", "Map 1k.", 1000), ("map two k", "Map 2 km", 2000)]:
            self.add("spoken", sp, {"result": "ok", "kind": "hud", "verb": "map", "params": {"range_m": m}}, "hud")
            self.add("written", wr, {"result": "ok", "kind": "hud", "verb": "map", "params": {"range_m": m}}, "hud")
        for n in range(1, 5):
            self.add("spoken", f"show drone {DIG[n]}", {"result": "ok", "kind": "hud", "verb": "show",
                                                        "asset_ref": f"drone{n}"}, "hud")
            self.add("written", f"Show Drone {n}.", {"result": "ok", "kind": "hud", "verb": "show",
                                                     "asset_ref": f"drone{n}"}, "hud")
            self.add("spoken", f"drone {DIG[n]} status", {"result": "ok", "kind": "query", "verb": "status",
                                                          "asset_ref": f"drone{n}"}, "qry")
        self.add("spoken", "status", {"result": "ok", "kind": "query", "verb": "status"}, "qry")
        self.add("written", "Status?", {"result": "ok", "kind": "query", "verb": "status"}, "qry")

    def run(self) -> list[dict]:
        for _ in range(230):
            self.command("spoken")
        for _ in range(230):
            self.command("written")
        self.stops()
        self.rejects()
        self.say_agains()
        self.responses()
        return self.rows


def main() -> None:
    rows = Gen().run()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w") as fh:
        for row in rows:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    print(f"wrote {len(rows)} fixtures to {OUT}")


if __name__ == "__main__":
    main()
