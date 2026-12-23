"""Turning what the user said, now or on an earlier form, into values for this form's fields.

Pure functions, like the planner: no browser, no model, no database.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.browser.snapshot import FormField
from app.forms.classifier import normalize_label
from app.forms.topics import stance

# ------------------------------------------------------------------ radio groups are one question


@dataclass(frozen=True, slots=True)
class RadioGroup:
    key: str  # what its answer is stored by
    label: str
    members: tuple[FormField, ...]

    @property
    def ref(self) -> str:
        return self.members[0].ref

    @property
    def options(self) -> list[str]:
        return [m.label for m in self.members]

    @property
    def required(self) -> bool:
        return any(m.required for m in self.members) or bool(re.search(r"[*✱]|\brequired\b", self.label, re.I))

    @property
    def answered(self) -> bool:
        return any(m.checked is True for m in self.members)

    def member(self, value: str) -> FormField | None:
        hits = [m for m in self.members if normalize_label(m.label) == normalize_label(value)]
        return hits[0] if len(hits) == 1 else None


def radio_groups(fields: list[FormField], step: str = "") -> dict[str, RadioGroup]:
    """Every radio button's ref -> the group it belongs to."""
    by_name: dict[str, list[FormField]] = {}
    for f in fields:
        if f.role == "radio" and f.group and not f.disabled:
            by_name.setdefault(f"{f.frame_url or ''}|{f.section or ''}|{f.group}", []).append(f)
    out: dict[str, RadioGroup] = {}
    for name, members in by_name.items():
        group = RadioGroup(f"{step}|radios|{name}", members[0].group or "", tuple(members))
        out.update({m.ref: group for m in members})
    return out


def matching_option(value: str, options: list[str] | tuple[str, ...]) -> str | None:
    """The page's own wording of a choice the user gave before, or None when it isn't offered."""
    hits = [o for o in options if normalize_label(o) == normalize_label(value)]
    return hits[0] if len(hits) == 1 else None


# ------------------------------------------------------------------ the same question at another company

_THEM = re.compile(r"\b(us|our|ours|we|this (role|job|company|position|team|organi[sz]ation))\b")
_SAME_EVERYWHERE = re.compile(r"\bhear about\b|\breferr|\bfind (us|out)\b|\blearn(ed|t)? about\b|\bdiscover")
_SUFFIX = re.compile(r"\b(inc|llc|ltd|limited|pvt|private|corp|corporation|gmbh|plc|technologies|technology|labs|solutions)\b")
# What is never kept, whatever the question is called: numbers that identify a person, health, and
# questions that only make sense beside the one above them.
_NEVER = re.compile(
    r"\b(aadhaa?r|pan (card|number|no)|passport|ssn|social security|national id|bank account|account number|ifsc|uan|"
    r"driving licen[cs]e|licen[cs]e number|medical|health|illness|pregnan|vaccin|covid)\b"
    r"|^if (you|yes|no|so|not|applicable|selected|the answer|your answer|other)\b")


def general_question(question: str, company: str = "") -> tuple[str, bool]:
    """(the question without the company's name, whether its true answer can differ by company)."""
    text = normalize_label(question)
    about = False
    whole = normalize_label(company)
    core = re.sub(r"\s+", " ", _SUFFIX.sub(" ", whole)).strip()
    for name in dict.fromkeys(n for n in (whole, core) if len(n) >= 3):
        text, n = re.subn(rf"\b{re.escape(name)}\b", "this company", text)
        about = about or n > 0
    if not _SAME_EVERYWHERE.search(text):
        about = about or bool(_THEM.search(text))
    else:  # "How did you hear about Acme?" and "...about this role?" are the same question
        about, text = False, re.sub(r"\b(this|our) (company|job|role|position|opening|opportunity|organi[sz]ation)\b", "us", text)
    return re.sub(r"\s+", " ", text).strip(), about


def may_keep(question: str) -> bool:
    return bool(normalize_label(question)) and not _NEVER.search(normalize_label(question))


# ------------------------------------------------------------------ "If you answered no, type N/A"

_TYPE_THIS = re.compile(
    r"""\bif\s+(?:you\s+(?:answered|selected|chose|said)|your\s+answer\s+(?:is|was)|)\s*["'“‘]?(?P<when>no|yes)["'”’]?\s*
        (?:to\s+the\s+(?:above|previous)(?:\s+question)?)?\s*,?\s*(?:then\s+)?(?:please\s+)?
        (?:type|enter|write|put|fill\s+in|answer|respond(?:\s+with)?)\s+
        ["'“‘]?(?P<text>n\s*/\s*a|not\s+applicable|none|nil|no)["'”’]?""", re.I | re.X)


# "If yes, please share their name" beside a No needs nothing, but the box is often required.
_ONLY_IF_YES = re.compile(r"""^\W*if\s+(?:so|yes|you\s+(?:answered|selected|chose|said)\s*["'“‘]?yes|your\s+answer\s+(?:is|was)\s*["'“‘]?yes)\b""", re.I)


def is_follow_up(question: str) -> bool:
    """It says what to type for an answer above it, or asks more only after a yes, so it waits for that answer."""
    return bool(_TYPE_THIS.search(question) or _ONLY_IF_YES.search(question))


def follow_up_value(question: str, above: str | None) -> str | None:
    """What a follow-up says to type for the answer given above it, when it says so in words."""
    if not above:
        return None
    for m in _TYPE_THIS.finditer(question):
        if normalize_label(above).split(" ")[0:1] == [m["when"].lower()]:
            return re.sub(r"\s+", " ", m["text"]).replace(" / ", "/").upper() if "/" in m["text"] else m["text"]
    return "N/A" if _ONLY_IF_YES.search(question) and stance(above) == "no" else None
