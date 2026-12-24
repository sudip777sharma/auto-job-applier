"""Keeping the answers the user gives while applying, so that no form asks for them again.

The user, 24 Dec 2026: "I gave him for the one job. It should have remembered it, right?" So everything is kept unless
the user unticks it, pay and personal answers (gender, ethnicity) too, on this computer only. A saved answer goes in
without a question and stands on the review before anything is sent; changing it there changes what is remembered.

Facts go to the profile. Any other answer is kept under its question, without the company's name, and found again by
the question's words or its meaning (app/profile/recall.py). An answer that is only this form's way of saying a saved
fact ("11 - 15 LPA") is kept under the question and doesn't replace the fact.

Never kept: consents and declarations, passwords and codes, identity numbers, health, and a follow-up like "If yes,
which one?", which means nothing without the question above it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import psycopg

from app.browser.snapshot import FormField
from app.forms.answers import general_question, may_keep
from app.forms.choices import YES_NO_KEYS, duration_days, lakhs
from app.forms.classifier import FieldKind, classify, normalize_label
from app.forms.topics import one_thing, stance
from app.profile import store as pstore
from app.profile.models import PERSONAL_KEYS, SENSITIVE_KEYS, CandidateFact, FactKey, FactStatus, FactValue, shape_problem, with_scheme
from app.storage import repository as repo

NUMBER_KEYS: dict[FactKey, type] = {FactKey.NOTICE_PERIOD_DAYS: int, FactKey.GRADUATION_YEAR: int,
                                    FactKey.TOTAL_EXPERIENCE_YEARS: float}
LIST_KEYS = frozenset({FactKey.PREFERRED_LOCATIONS, FactKey.SKILLS})
_ONE_COMPANY = re.compile(r"\b(join|this (role|job|company|position|team)|us|our|you want|why (do|would) you)\b")
_ANY_COMPANY = re.compile(r"\bhear about\b|\breferr")
NEVER_KEPT = frozenset({"upload", "confirm_next", "confirm_generated", "use_skill", "no_submit"})


@dataclass(frozen=True)
class Memory:
    kind: str  # "fact" or "answer"
    key: FactKey | None
    default: bool  # whether "remember this" starts ticked
    sensitive: bool

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "key": self.key.value if self.key else None, "default": self.default,
                "sensitive": self.sensitive}


def _field(question: dict[str, Any]) -> FormField:
    role = str(question.get("role", "textbox"))
    return FormField(ref=str(question.get("ref", "")), role="combobox" if role == "radiogroup" else role,
                     label=question.get("label") or "", value=None, placeholder=None, checked=None, disabled=False,
                     required=False, invalid=False, options=tuple(question.get("options") or ()))


def memory_for(question: dict[str, Any]) -> Memory | None:
    """Where an answer to this question can be kept; None when it must never be stored."""
    label = question.get("label") or ""
    if question.get("key") in {"after_send", "site_code", "human_check", "own_chrome"}:
        return None  # about this one application, not about the user
    if question.get("outcome") in NEVER_KEPT or question.get("kind") in {"credential", "declaration"} or not label.strip():
        return None
    if question.get("outcome") == "user_only" and question.get("kind") != "personal":
        return None  # something to do in the browser, not a question
    found = classify(_field(question))
    if found.kind in {FieldKind.CREDENTIAL, FieldKind.DECLARATION}:
        return None
    personal = found.kind is FieldKind.PROTECTED_ATTRIBUTE
    if found.key and found.kind in {FieldKind.FACT, FieldKind.PROTECTED_ATTRIBUTE} and not question.get("saved"):
        return Memory("fact", found.key, default=True, sensitive=found.key in SENSITIVE_KEYS or personal)
    if not may_keep(label):
        return None
    if found.kind is FieldKind.FREE_TEXT_QUESTION:
        text = normalize_label(label)
        return Memory("answer", None, default=bool(_ANY_COMPANY.search(text)) or not _ONE_COMPANY.search(text),
                      sensitive=False)
    return Memory("answer", None, default=True, sensitive=personal)


def typed_value(key: FactKey, value: str) -> FactValue | None:
    """The stored form of an answer, or None when it doesn't fit the fact ("about 2 or 3" for a number)."""
    value = value.strip()
    if not value:
        return None
    if key is FactKey.NOTICE_PERIOD_DAYS and (days := duration_days(value)) is not None:
        return days  # "2 months" is 60 days, not 2
    if key in NUMBER_KEYS:
        numbers = re.findall(r"\d+(?:\.\d+)?", value)
        return NUMBER_KEYS[key](float(numbers[0])) if len(numbers) == 1 else None
    if key in LIST_KEYS:
        return [p.strip() for p in value.split(",") if p.strip()] or None
    if key in {FactKey.CURRENT_CTC, FactKey.EXPECTED_CTC} and (amount := lakhs(value)) is not None:
        return f"{amount:g} LPA"  # one way of writing it, so that each form gets its own unit
    if key in YES_NO_KEYS and (said := stance(value)) in {"yes", "no"}:
        return said.capitalize()  # "No, I am not a veteran" is No on every other form
    return with_scheme(key, value)


def remember(conn: psycopg.Connection, questions: list[dict[str, Any]], answers: dict[str, str],
             wanted: set[str], company: str = "") -> list[str]:
    """Save the ticked answers. Returns one line per question for the user, saved or not."""
    out: list[str] = []
    for q in questions:
        ref, value = q.get("ref"), (answers.get(q.get("ref", "")) or "").strip()
        memory = memory_for(q)
        if not memory or not value or ref not in wanted:
            continue
        if one_thing(q["label"]) and re.fullmatch(r"(?:[0o] ?[-.]? ?)?other", value.lower()):
            continue  # "0 - Other" stood in for a university that one company's list doesn't have
        if memory.kind == "answer":
            free_text = classify(_field(q)).kind is FieldKind.FREE_TEXT_QUESTION
            pstore.approve_answer(conn, q["label"] if free_text else general_question(q["label"], company)[0], value, [],
                                  options=q.get("options") or [], company=company)
        else:
            assert memory.key is not None
            stored = typed_value(memory.key, value)
            if stored is None:
                out.append(f"{q['label']}: not saved, it needs a single number" if memory.key in NUMBER_KEYS
                           else f"{q['label']}: not saved")
                continue
            try:
                fact = CandidateFact(key=memory.key, value=stored, status=FactStatus.VERIFIED,
                                     source="user:while_applying")
            except ValueError as exc:  # "not an email" is not kept as the user's email
                out.append(f"{q['label']}: not saved, {shape_problem(memory.key, stored) or exc}")
                continue
            repo.save_fact(conn, fact)
            conn.commit()
        out.append(q["label"])
    return out


# What the model chose or wrote, which the user then read on the review and sent: as good as the user's own words. What a
# rule picked from the resume ("picked:") is not kept: it costs nothing to pick again, and a rule that was wrong once would
# otherwise stay wrong for good (Node.js as the main language of a Java developer, on HackerRank's form).
_LEARNED = ("picked by the model:", "generated:confirmed")


def learn_from_sent(conn: psycopg.Connection, filled: list[dict[str, Any]], company: str = "") -> int:
    """After the user pressed send: keep what the app had worked out for this form, for the next one that asks it."""
    kept = 0
    for f in filled:
        if not str(f.get("source", "")).startswith(_LEARNED) or not str(f.get("value") or "").strip():
            continue
        question, about_them = general_question(f["label"], company)
        memory = memory_for({"label": f["label"], "role": f.get("role", "textbox"), "options": f.get("options") or [], "outcome": "needs_user"})
        if about_them or memory is None or not memory.default or pstore.has_approved_answer(conn, question):
            continue
        pstore.approve_answer(conn, f["label"] if f["source"].startswith("generated") else question, str(f["value"]), [],
                              options=f.get("options") or [], company=company, source="picked by the app, sent by you")
        kept += 1
    return kept


__all__ = ["Memory", "PERSONAL_KEYS", "learn_from_sent", "memory_for", "remember", "typed_value"]
