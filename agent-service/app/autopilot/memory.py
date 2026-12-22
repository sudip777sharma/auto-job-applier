"""Keeping the answers the user gives while applying, so the next form doesn't ask again.

Facts go to the profile, reusable written answers to the approved answers. A fact that
is sensitive (salary, date of birth, work authorization) is kept only when the user
ticks the box, and the planner still asks before each use (Outcome.NEEDS_APPROVAL).
An answer that names one company ("Why do you want to join us?") is not kept by
default, so it can't turn up on another company's form.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import psycopg

from app.browser.snapshot import FormField
from app.forms.classifier import FieldKind, classify, normalize_label
from app.profile import store as pstore
from app.profile.models import SENSITIVE_KEYS, CandidateFact, FactKey, FactStatus, FactValue, shape_problem, with_scheme
from app.storage import repository as repo

NUMBER_KEYS: dict[FactKey, type] = {FactKey.NOTICE_PERIOD_DAYS: int, FactKey.GRADUATION_YEAR: int,
                                    FactKey.TOTAL_EXPERIENCE_YEARS: float}
LIST_KEYS = frozenset({FactKey.PREFERRED_LOCATIONS, FactKey.SKILLS})
_ONE_COMPANY = re.compile(r"\b(join|this (role|job|company|position|team)|us|our|you want|why (do|would) you)\b")
_ANY_COMPANY = re.compile(r"\bhear about\b|\breferr")
NEVER_KEPT = frozenset({"user_only", "upload", "confirm_next", "confirm_generated"})


@dataclass(frozen=True)
class Memory:
    kind: str  # "fact" or "answer"
    key: FactKey | None
    default: bool  # whether "remember this" starts ticked
    sensitive: bool

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "key": self.key.value if self.key else None, "default": self.default,
                "sensitive": self.sensitive}


def memory_for(question: dict[str, Any]) -> Memory | None:
    """Where an answer to this question can be kept; None when it must never be stored."""
    label = question.get("label") or ""
    if question.get("outcome") in NEVER_KEPT or not label.strip():
        return None
    found = classify(FormField(ref=str(question.get("ref", "")), role=str(question.get("role", "textbox")), label=label,
                               value=None, placeholder=None, checked=None, disabled=False, required=False, invalid=False))
    if found.kind is FieldKind.FACT and found.key:
        sensitive = found.key in SENSITIVE_KEYS
        return Memory("fact", found.key, default=not sensitive, sensitive=sensitive)
    if found.kind is FieldKind.FREE_TEXT_QUESTION:
        text = normalize_label(label)
        return Memory("answer", None, default=bool(_ANY_COMPANY.search(text)) or not _ONE_COMPANY.search(text),
                      sensitive=False)
    return None  # credentials, declarations, protected attributes and unknown fields are never kept


def typed_value(key: FactKey, value: str) -> FactValue | None:
    """The stored form of an answer, or None when it doesn't fit the fact ("about 2 or 3" for a number)."""
    value = value.strip()
    if not value:
        return None
    if key in NUMBER_KEYS:
        numbers = re.findall(r"\d+(?:\.\d+)?", value)
        return NUMBER_KEYS[key](float(numbers[0])) if len(numbers) == 1 else None
    if key in LIST_KEYS:
        return [p.strip() for p in value.split(",") if p.strip()] or None
    return with_scheme(key, value)


def remember(conn: psycopg.Connection, questions: list[dict[str, Any]], answers: dict[str, str],
             wanted: set[str]) -> list[str]:
    """Save the ticked answers. Returns one line per question for the user, saved or not."""
    out: list[str] = []
    for q in questions:
        ref, value = q.get("ref"), (answers.get(q.get("ref", "")) or "").strip()
        memory = memory_for(q)
        if not memory or not value or ref not in wanted:
            continue
        if memory.kind == "answer":
            pstore.approve_answer(conn, q["label"], value, [])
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
