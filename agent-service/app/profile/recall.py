"""What the user already answered, found when a form asks the same thing in other words.

An exact match comes first. Then the 46 MB search model (all-minilm) compares the question with every saved one:
"Would you be okay with 5 days work from office?" and "This is a 5 day work from office role. Is that comfortable
for you?" are close in meaning. Close isn't the same, though: "current CTC" and "expected CTC", or "years of Java"
and "years of Python", are close too. So the words that make two questions different are compared as well, and an
answer goes in without asking only when both agree. Measured on the user's laptop with 609 wordings from real forms:
above SURE every pair of questions that the guard lets through means the same; between MAYBE and SURE about half do
(24 pairs in 214 forms). Those are shown to the user with the old answer filled in, and one press settles it: from then
on that wording is known too. The local model (qwen3:4b) was tried as the judge there and left out: asked one way it
called all of 26 pairs the same, asked another way it missed 12 of the 20 that are.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import psycopg

from app.discovery.facts import skills_in
from app.forms.answers import general_question
from app.forms.topics import one_thing, plain, without_hints
from app.llm.line_search import vectors_of
from app.matching.places import canonical, places_in
from app.profile.store import find_approved_answer
from app.rag.embed import Embedder, EmbeddingUnavailable, cosine

log = logging.getLogger(__name__)

SURE, MAYBE = 0.86, 0.74
LOOK_AT = 4  # how many of the closest saved questions are considered

# Pairs of words that turn one question into another one.
_APART = (
    ({"current", "currently", "present", "existing"}, {"expected", "expect", "desired", "expectation", "expectations"}),
    ({"first", "given"}, {"last", "family", "surname"}),
    ({"fixed", "base", "basic"}, {"variable", "bonus", "incentive", "incentives", "stock", "stocks", "equity", "rsu", "rsus", "esop", "esops"}),
    ({"relevant"}, {"total", "overall"}),
    ({"basic", "minimum", "required"}, {"preferred", "desired"}),
    ({"start", "join", "joining"}, {"last"}),
    ({"relative", "relatives", "family", "friend", "friends"}, {"you", "yourself"}),
    ({"min", "minimum"}, {"max", "maximum"}),
    ({"day", "days"}, {"month", "months", "weeks"}),
    ({"manage", "managed", "managing", "management", "people", "team"}, {"yourself", "hands"}),
)
_TELLING = re.compile(r"\b(?:government|official|military|client|vendor|supplier|competitor|referred|convicted|felony|lawsuit|bankrupt\w*|non ?compete|non ?solicit\w*|agreement|"
                      r"licen[cs]e\w*|certif\w+|degree|passport|citizen\w*|visa|sponsor\w*|shifts?|night|weekends?|travel|relocat\w+|hybrid|remote|office|onsite|bond|laptop|"
                      r"whatsapp|sms|marketing|disciplin\w+|interview|notice|salary|ctc|bonus|stock|variable|fixed)\b")
_SHAPES = (("number", re.compile(r"\bhow (?:many|much|long|soon)\b|\b(?:years?|yrs?|number|months?) of\b|\byears\b")), ("rate", re.compile(r"^(?:rate|how (?:would you rate|comfortable|familiar|proficient))\b")),
           ("yes or no", re.compile(r"^(?:are|is|do|does|did|have|has|had|will|would|can|could|were|was)\b")), ("words", re.compile(r"^(?:what|which|why|where|who|describe|explain|list)\b")))
_LEAD = re.compile(r"^(?:(?:please|kindly|can you|could you|briefly|tell us|let us know|confirm|mention|specify|state|provide|share|select|indicate)\s+)+(?:if |whether |us )?")


@dataclass(frozen=True, slots=True)
class Recalled:
    id: int
    question: str
    answer: str
    sure: bool  # the same question: goes in without asking. Otherwise it is only suggested
    score: float
    how: str = "words"  # "words", "meaning" or "alike"


def gist(question: str, company: str = "") -> str:
    """The question as it is compared: without hints in brackets, the company's name and "please"."""
    text = general_question(without_hints(question), company)[0] or general_question(question, company)[0]
    return _LEAD.sub("", text).strip() or text


def _telling(text: str) -> set[str]:
    return {re.sub(r"(?:s|ed|ing|ion)$", "", m)[:7] for m in _TELLING.findall(plain(text))}


def _shape(text: str) -> str | None:
    """What kind of answer it wants: "how many years of Java" isn't "do you have experience in Java"."""
    return next((name for name, rx in _SHAPES if rx.search(text)), None)


def set_apart(a: str, b: str) -> bool:
    """Do these two questions name different things: another number, technology, city, or side of a pair?"""
    x, y = plain(a), plain(b)
    if (p := _shape(x)) and (q := _shape(y)) and p != q:
        return True
    if set(re.findall(r"\d+(?:\.\d+)?", x)) != set(re.findall(r"\d+(?:\.\d+)?", y)):
        return True
    if set(skills_in(a)) != set(skills_in(b)) or {canonical(p) for p in places_in(a)} != {canonical(p) for p in places_in(b)}:
        return True
    p, q = set(x.split()), set(y.split())
    if any((p & one and q & two and not p & two and not q & one) or (p & two and q & one and not p & one and not q & two) for one, two in _APART):
        return True
    return _telling(a) != _telling(b)


def _meanings(conn: psycopg.Connection, embedder: Embedder, rows: list[dict]) -> list[list[float]]:
    """The saved questions as numbers, worked out once and kept beside them."""
    tag = lambda r: f"{embedder.model}|{gist(r['question'])}"  # noqa: E731
    stale = [r for r in rows if not r["meaning"] or r["meaning_of"] != tag(r)]
    if stale:
        for r, vector in zip(stale, vectors_of(embedder, [gist(r["question"]) for r in stale])):
            r["meaning"] = vector
            conn.execute("UPDATE approved_answers SET meaning = %s, meaning_of = %s WHERE id = %s", (vector, tag(r), r["id"]))
        conn.commit()
    return [r["meaning"] for r in rows]


def recall(conn: psycopg.Connection, embedder: Embedder | None, question: str, company: str = "") -> Recalled | None:
    """The saved answer to this question, or None. Never one that memory_for refuses to keep: those aren't stored.

    The same words, or clearly the same meaning: used. Close: suggested to the user. Anything further away is asked.
    """
    asked = general_question(question, company)[0]
    if row := find_approved_answer(conn, asked):
        return Recalled(row["id"], asked, row["answer"], True, 1.0, "words")
    rows = conn.execute("SELECT id, question, answer, meaning, meaning_of FROM approved_answers ORDER BY id").fetchall()
    if (thing := one_thing(question)) and (same := [r for r in rows if one_thing(r["question"]) == thing]):
        return Recalled(same[-1]["id"], same[-1]["question"], same[-1]["answer"], True, 1.0, "words")
    if not rows or embedder is None or embedder.model == "hashing-256":  # the test double compares letters, not meaning
        return None
    mine = gist(question, company)
    try:
        [of_mine] = vectors_of(embedder, [mine])
        scored = sorted(((cosine(of_mine, v), -r["id"], r) for r, v in zip(rows, _meanings(conn, embedder, rows))), key=lambda x: x[:2], reverse=True)
    except EmbeddingUnavailable:
        log.info("search model not available; only the same words are recognised")
        return None
    for score, _, r in scored[:LOOK_AT]:
        if score < MAYBE:
            break
        if set_apart(mine, gist(r["question"])):
            continue  # "expected" beside "current": look at the next one
        same = score >= SURE
        if same:
            conn.execute("UPDATE approved_answers SET use_count = use_count + 1 WHERE id = %s", (r["id"],))
            conn.commit()
        return Recalled(r["id"], r["question"], r["answer"], same, round(score, 3), "meaning" if same else "alike")
    return None
