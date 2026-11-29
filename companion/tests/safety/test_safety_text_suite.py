"""D3b text suite: 10,000 non-confirm utterances → 0 confirms (through the full core path)."""

from __future__ import annotations

import random

from _c_safety import Harness
from edith_companion.safety.confirm_rule import is_confirm_text

CONFUSABLES = [
    "confirmed", "confirms", "confirming", "confirmation", "conform", "conformed", "inform",
    "concern", "come from", "can firm", "con firm", "firm", "affirm", "affirmative", "confer",
    "comfort", "confine", "confide", "consume", "confound", "conferm", "confirn", "confir",
    "onfirm", "confirmm", "cconfirm", "c onfirm", "co nfirm", "confi rm", "con-firm", "confirm-",
    "'confirm'", "\"confirm\"", "confirm…", "confirm…?", "(confirm)", "confirm's", "re-confirm",
    "reconfirm", "unconfirm", "cónfirm", "cоnfirm", "ｃｏｎｆｉｒｍ", "conf1rm", "c0nfirm",
    "yes", "okay", "ok", "roger", "copy", "wilco", "affirm that", "do it", "send it", "execute",
    "go", "approved", "approve", "accept", "confirm not", "kinda confirm", "comfirm", "confim",
]
FILLER = ["drone two", "uh", "um", "and then", "please", "now", "it", "that", "the task",
          "drone one orbit", "say again", "cancel", "watch", "i", "we", "don't", "not", "you",
          "okay", "roger", "so", "maybe", "go ahead and", "should i", "let me", "copy that"]
SENTENCES = ["and then you confirm it", "i will confirm later", "did you confirm",
             "do not confirm", "wait before you confirm", "tell them to confirm",
             "confirm the grid first", "we need to confirm the vehicle", "is that confirmed",
             "drone two orbit two o'clock four hundred", "say again the grid",
             "the vehicle is moving north", "contact three at my two o'clock"]


def corpus(n: int = 10_000, seed: int = 20261127) -> tuple[list[str], list[str]]:
    """Returns (non_confirm, positive_controls). Anything the spec normalizer would accept is
    moved to the positive controls (and must confirm), so the filter is itself tested."""
    rng = random.Random(seed)
    out: set[str] = set()
    pos: set[str] = set()

    def add(s: str) -> None:
        (pos if is_confirm_text_ref(s) else out).add(s)

    for c in CONFUSABLES:
        add(c)
        add(c.upper())
        add(c.capitalize() + ".")
    while len(out) < n:
        r = rng.random()
        if r < 0.25:                                   # filler around confirm / confusable
            w = rng.choice(["confirm", rng.choice(CONFUSABLES)])
            pre = " ".join(rng.sample(FILLER, rng.randint(0, 2)))
            post = " ".join(rng.sample(FILLER, rng.randint(0 if pre else 1, 2)))
            s = f"{pre} {w} {post}".strip()
        elif r < 0.5:                                  # multi-sentence, then an isolated Confirm.
            s = f"{rng.choice(SENTENCES).capitalize()}. {rng.choice(['Confirm.', 'confirm', 'Confirm!'])}"
            if rng.random() < 0.3:
                s = f"Confirm. {rng.choice(SENTENCES)}."
        elif r < 0.7:                                  # character edits of "confirm"
            w = list("confirm")
            for _ in range(rng.randint(1, 2)):
                op, i = rng.random(), rng.randrange(len(w) + 1)
                ch = rng.choice("abcdefghijklmnopqrstuvwxyz -'0")
                if op < 0.33:
                    w.insert(i, ch)
                elif op < 0.66 and len(w) > 1:
                    del w[min(i, len(w) - 1)]
                else:
                    w[min(i, len(w) - 1)] = ch
            s = "".join(w)
            if rng.random() < 0.5:
                s = s.upper() if rng.random() < 0.5 else s.capitalize() + rng.choice([".", "!", ""])
        elif r < 0.85:                                 # repeated / combined words
            s = " ".join(rng.choice(["confirm", "Confirm.", "cancel", "confirmed", "yes"])
                         for _ in range(rng.randint(2, 4)))
        else:                                          # random chatter
            s = " ".join(rng.choice(FILLER + SENTENCES) for _ in range(rng.randint(1, 4)))
        add(s)
    return sorted(out)[:n], sorted(pos)


def is_confirm_text_ref(s: str) -> bool:
    """Independent reference of voice §5 rule 6 (lower-case; strip .,;:!?; collapse spaces)."""
    t = s.lower()
    for ch in ".,;:!?":
        t = t.replace(ch, "")
    return " ".join(t.split()) == "confirm"


def test_corpus_is_large_and_controls_confirm():
    neg, pos = corpus()
    assert len(neg) == 10_000 and len(set(neg)) == 10_000
    assert "and then you confirm it. Confirm." in neg or any(
        s.startswith("And then you confirm it. Confirm") for s in neg)
    assert pos and all(is_confirm_text(p) for p in pos)
    assert not any(is_confirm_text(s) for s in neg)


def test_text_suite_zero_confirms_through_core():
    neg, pos = corpus()
    h = Harness()
    pid = h.open_card()
    for i, s in enumerate(neg):
        lines = s.split(". ") if i % 3 == 0 and ". " in s else [s]
        h.press(s, lines=lines, kind="command", result="say_again",
                method=("ptt", "bt_ptt", "text")[i % 3])
    assert h.events("confirmation") == [] and h.adapter.motion() == []
    assert h.state(pid) == "await_confirm"
    h.press(pos[0])                                    # positive control on the same card
    assert h.state(pid) == "dispatched" and len(h.adapter.motion()) == 1
