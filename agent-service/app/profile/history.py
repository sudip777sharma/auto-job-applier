"""The boxes about the user's jobs and studies, filled from the dated entries of their own profile.

Greenhouse asks for "Company name, Title, Start date month, Start date year, End date month, End date year, Current role"
and then for "School, Degree, Discipline" with the same names for the dates, and no heading says which is which. So the
order of the boxes does: dates after a "Company name" are the job's, dates after a "School" are the school's.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from app.browser.snapshot import FormField
from app.forms.topics import one_thing, plain, without_hints
from app.profile.years import MONTHS

_COMPANY = re.compile(r"^(?:(?:current|most recent|latest|previous|last|your) )*(?:company|employer|organi[sz]ation)(?: name)?$|^name of (?:the )?(?:company|employer|organi[sz]ation)$")
_TITLE = re.compile(r"^(?:(?:current|most recent|latest|your|job|position|role) )*(?:title|designation)$|^(?:job|position|role)$")
_DATE = re.compile(r"^(start|end|from|to|joining|leaving)(?: date)? (month|year)$|^(month|year) (?:of )?(start|end|joining|leaving)(?: date)?$")
_NOW = re.compile(r"^(?:current (?:role|position|job|employer)|i (?:am )?(?:currently |still )*(?:work|working)(?: here| there| in this role)?|(?:is this )?your current (?:role|job|position|employer)|currently (?:work|working|employed) here|present)$")
NEAR = 8  # a "Company name" with none of its other boxes this close is a question of its own


@dataclass(frozen=True, slots=True)
class Known:
    value: str
    because: str
    choose: Callable[[tuple[str, ...]], str | None] | None = None
    otherwise: str | None = None  # what to take when a list doesn't have the value


def _day(value: Any) -> date | None:
    return value if isinstance(value, date) else date.fromisoformat(value) if isinstance(value, str) and value else None


def _part(label: str) -> tuple[str, str] | None:
    """("start", "month") for "Start date month"."""
    if not (m := _DATE.search(plain(without_hints(label)))):
        return None
    side, unit = (m[1], m[2]) if m[1] else (m[4], m[3])
    return ("end" if side in {"end", "to", "leaving"} else "start"), unit


def _role_in_a_job(label: str) -> str | None:
    text = plain(without_hints(label))
    return "company" if _COMPANY.search(text) else "title" if _TITLE.search(text) else "now" if _NOW.search(text) else "date" if _part(label) else None


_LEVELS = (
    (re.compile(r"\b(?:ph ?d|doctor\w*)\b"), re.compile(r"\b(?:ph ?d|doctor\w*)\b")),
    (re.compile(r"\bmasters?\b|\bm[ .]?(?:tech|sc|ca|e|s)\b"), re.compile(r"\bmaster ?s\b|\bm[ .]?tech\b|\bpost ?graduate\b")),
    (re.compile(r"\bbachelors?\b|\bb[ .]?(?:tech|sc|ca|com|e|a|s)\b"), re.compile(r"\bbachelor ?s?\b|\bb[ .]?tech\b|\bundergraduate\b")),
)


def _level(degree: str) -> Callable[[tuple[str, ...]], str | None]:
    """"Bachelor of Technology" is "Bachelor's Degree" on a list of levels."""
    text = plain(degree)
    wanted = next((option for said, option in _LEVELS if said.search(text)), None)

    def choose(names: tuple[str, ...]) -> str | None:
        same = [n for n in names if plain(n) == text]
        fits = same or [n for n in names if wanted is not None and wanted.search(plain(n))]
        return fits[0] if len(fits) == 1 else None

    return choose


def education_answer(items: Sequence[Mapping[str, Any]], question: str) -> Known | None:
    """"University" -> "Veer Surendra Sai University of Technology", or None when the question or the entry isn't clear."""
    asked = one_thing(question)
    studied = [i for i in items if i.get("kind") == "education"]
    if asked is None or not studied:
        return None
    last = max(studied, key=lambda i: str(i.get("end_date") or i.get("start_date") or ""))
    title = re.sub(r"\s+", " ", str(last.get("title") or "")).strip()
    degree, _, field = (x.strip() for x in re.sub(r"\s+(?:in|[-–—])\s+", ", ", title, count=1).partition(","))
    if asked == "school":
        name = re.sub(r"\s*\([^)]*\)", "", str(last.get("organization") or "")).split(",")[0].strip()
        return Known(name, "your education entry", otherwise="Other") if name else None
    if asked == "degree":
        return Known(degree, "your education entry", choose=_level(degree)) if degree else None
    return Known(field, "your education entry") if field else None


@dataclass(frozen=True, slots=True)
class History:
    known: dict[str, Known]  # ref -> what goes in
    job_boxes: frozenset[str]  # a date once typed for a school must never go in here
    moot: frozenset[str]  # the end of a job that hasn't ended: not asked, once "Current role" is ticked


def job_and_school(fields: Sequence[FormField], items: Sequence[Mapping[str, Any]]) -> History:
    """What the user's own entries say for the boxes of the job blocks, and for the dates of the school blocks."""
    def latest(kinds: set[str]) -> list[Mapping[str, Any]]:
        mine = [i for i in items if i.get("kind") in kinds]
        return sorted(mine, key=lambda i: (bool(i.get("is_current")), str(i.get("end_date") or ""), str(i.get("start_date") or "")), reverse=True)

    jobs, schools = latest({"experience", "internship"}), latest({"education"})
    here = [f for f in fields if f.frame_url is None and f.role not in {"button", "radio"}]
    known: dict[str, Known] = {}
    blocks: list[tuple[str, Mapping[str, Any] | None, list[tuple[FormField, str]]]] = []
    inside = False
    for n, f in enumerate(here):
        what = _role_in_a_job(f.label)
        if what == "company" and any(_role_in_a_job(x.label) in {"title", "date", "now"} for x in here[n + 1:n + NEAR]):
            count = sum(kind == "job" for kind, *_ in blocks)
            blocks.append(("job", jobs[count] if count < len(jobs) else None, []))
            inside = True
        elif one_thing(f.label) == "school":
            count = sum(kind == "school" for kind, *_ in blocks)
            blocks.append(("school", schools[count] if count < len(schools) else None, []))
            inside = True
        elif what is None and one_thing(f.label) is None:
            inside = False  # another question ends the block
        if inside and what is not None:
            blocks[-1][2].append((f, what))
    job_boxes, moot = set(), set()
    for kind, item, boxes in blocks:
        if kind == "job":
            job_boxes |= {f.ref for f, _ in boxes}
        if item is None:
            continue
        name, now = str(item.get("organization") or "").strip(), bool(item.get("is_current"))
        because = f"your entry for {name}" if name else "your own entry"
        ticks = kind == "job" and now and any(what == "now" and f.role in {"checkbox", "switch"} for f, what in boxes)
        for f, what in boxes:
            if what in {"company", "title"}:
                value = (name if what == "company" else str(item.get("title") or "").strip()) if kind == "job" else ""
                if value:
                    known[f.ref] = Known(value, because)
            elif what == "now":
                if ticks and f.role in {"checkbox", "switch"}:
                    known[f.ref] = Known("true", because)
            else:
                side, unit = _part(f.label) or ("start", "year")
                day = _day(item.get("start_date" if side == "start" else "end_date"))
                if side == "end" and now:
                    moot |= {f.ref} if ticks else set()
                elif day is not None:
                    known[f.ref] = Known(MONTHS[day.month - 1] if unit == "month" else str(day.year), because)
    return History(known, frozenset(job_boxes), frozenset(moot))


__all__ = ["History", "Known", "education_answer", "job_and_school"]
