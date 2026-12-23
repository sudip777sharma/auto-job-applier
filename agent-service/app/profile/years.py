"""How long the user has worked with something, added up from the dated entries of their own profile.

"How many years of Java?" is answered by the jobs that name Java, not by a model and not by asking: Infosys since
August 2024 is 2.4 years. Months that two entries share count once, an entry without dates counts for nothing, and
the total the user gave is never exceeded. Dated projects of the user's own count only when the user's total does
include them, and never for a question about paid or professional work.

The number goes on the form with the entries it comes from beside it on the review. It is worked out anew each time,
because it grows; what the user types instead is remembered and wins.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from app.discovery.facts import skills_in
from app.forms.choices import experience_range, real_options, years_choice
from app.forms.topics import plain, stance, without_hints

_FRONT = frozenset({"React", "React Native", "Angular", "Vue", "Next.js", "HTML", "CSS"})
_BACK = frozenset({"Java", "Kotlin", "Scala", "Go", "C#", ".NET", "PHP", "Ruby", "Node.js", "Express", "Spring Boot", "Spring", "Hibernate", "Django", "Flask", "FastAPI",
                   "GraphQL", "gRPC", "REST APIs", "Microservices", "Kafka", "RabbitMQ"})
_CLOUD = frozenset({"AWS", "Azure", "GCP"})
_DATA = frozenset({"SQL", "MySQL", "PostgreSQL", "Oracle", "SQL Server", "MongoDB", "Cassandra", "DynamoDB", "Redis"})
_AI = frozenset({"LLMs", "RAG", "LangChain", "Machine Learning", "Deep Learning", "PyTorch", "TensorFlow", "NLP"})
# A field of work, and what an entry has to name to count for it: one of each group.
_FIELDS = (
    (re.compile(r"\bfull ?stack\b"), (_FRONT, _BACK)),
    (re.compile(r"\bfront ?end\b|\bui (?:development|engineering)\b"), (_FRONT,)),
    (re.compile(r"\bback ?end\b|\bserver side\b|\bapi (?:development|design)\b|\bweb services\b"), (_BACK,)),
    (re.compile(r"\bcloud\b"), (_CLOUD,)),
    (re.compile(r"\bdatabases?\b"), (_DATA,)),
    (re.compile(r"\b(?:gen(?:erative)? ?ai|ai ?/? ?ml|machine learning|artificial intelligence)\b"), (_AI,)),
)
# One technology names another: Spring Boot is written in Java, and SQL is what MySQL speaks.
_SAME_AS = {"Java": {"Spring Boot", "Spring", "Hibernate"}, "Spring": {"Spring Boot"}, "SQL": {"MySQL", "PostgreSQL", "Oracle", "SQL Server"}, "JavaScript": {"React", "Node.js", "Next.js", "Angular", "Vue"}}

_HOW_LONG = re.compile(r"\b(?:years?|yrs?|yoe|how long)\b")
_WORK = re.compile(r"\b(?:exp\w*|work(?:ed|ing)?|us(?:e|ed|ing)|develop\w*|programming|coding|hands on|build\w*|built)\b")
_PAID = re.compile(r"\b(?:professional\w*|industry|industrial|commercial|corporate|enterprise|paid|full time|production|on the job|employment)\b")
_NOT_THIS = re.compile(r"\b(?:lead\w*|led|manag\w+|mentor\w*|team|people|relevant|total|overall|notice|graduat\w*|age|old|gap|bond|commit\w*|sales|support|domain|client facing|customer facing)\b")
_AT_LEAST = re.compile(r"\b(?:at least|minimum(?: of)?|more than|over)\s*(\d+)\b|\b(\d+)\s*(?:\+|or more|plus)?\s*(?:years?|yrs?)\b")
_ANY_OF = re.compile(r"\bor\b|/", re.I)
_YES_NO = re.compile(r"^(?:do|have|are|did)\b")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")


@dataclass(frozen=True, slots=True)
class Stretch:
    years: float
    because: str


def _day(value: Any) -> date | None:
    return value if isinstance(value, date) else date.fromisoformat(value) if isinstance(value, str) and value else None


def _names(item: Mapping[str, Any]) -> set[str]:
    text = "\n".join([str(item.get("title") or ""), str(item.get("description") or ""), *(item.get("skills") or [])])
    return set(skills_in(text))


def _span(item: Mapping[str, Any], today: date) -> tuple[date, date] | None:
    start = _day(item.get("start_date"))
    end = today if item.get("is_current") else _day(item.get("end_date"))
    return (start, min(end, today)) if start and end and start < end else None


def _length(spans: Iterable[tuple[date, date]]) -> float:
    """Years covered by these stretches of time; what they share counts once."""
    days, reached = 0, date.min
    for start, end in sorted(spans):
        start = max(start, reached)
        if end > start:
            days += (end - start).days
            reached = end
    return days / 365.25


def _said(item: Mapping[str, Any], span: tuple[date, date]) -> str:
    name = str(item.get("organization") or item.get("title") or "").strip()
    month = lambda d: f"{MONTHS[d.month - 1]} {d.year}"  # noqa: E731
    return f"{name} since {month(span[0])}" if item.get("is_current") else f"{name}, {month(span[0])} to {month(span[1])}"


def years_with(items: list[Mapping[str, Any]], question: str, *, total: float | None = None, today: date | None = None) -> Stretch | None:
    """How long the user has done what this question names, or None when no dated entry shows it."""
    today = today or date.today()
    asked = set(skills_in(question))
    fields = next((groups for rx, groups in _FIELDS if rx.search(plain(question))), None)
    if not asked and not fields:
        return None

    def shows(names: set[str]) -> bool:
        known = names | {t for t, others in _SAME_AS.items() if others & names}
        if asked:
            return bool(asked & known) if _ANY_OF.search(question) else asked <= known
        return all(group & known for group in fields or ())

    paid, own = [], []
    for item in items:
        if (span := _span(item, today)) and shows(_names(item)):
            (paid if item.get("kind") in {"experience", "internship"} else own if item.get("kind") == "project" else []).append((span, item))
    jobs = _length(s for item in items if item.get("kind") in {"experience", "internship"} and (s := _span(item, today)))
    counts = paid if _PAID.search(plain(question)) or total is None or total < jobs + 0.4 else [*paid, *own]
    if not counts:
        return None
    years = round(_length(span for span, _ in counts), 1)
    if total is not None:
        years = min(years, float(total))
    return Stretch(years, "; ".join(_said(item, span) for span, item in sorted(counts, key=lambda x: x[0], reverse=True))) if years > 0 else None


def asks_for_years(question: str, options: Iterable[str] = ()) -> bool:
    """Does this want a number of years with something? The total is a saved fact and is not asked here."""
    text = plain(without_hints(question)) or plain(question)
    if _NOT_THIS.search(text):
        return False
    return bool(_WORK.search(text)) and (bool(_HOW_LONG.search(text)) or sum(experience_range(o) is not None for o in options) >= 2)


def years_answer(items: list[Mapping[str, Any]], question: str, options: Iterable[str] = (), *, total: float | None = None,
                 today: date | None = None, whole: bool = False) -> tuple[str, str] | None:
    """(what goes on the form, why), or None: then the user is asked. ``whole``: the box takes whole numbers only."""
    offered = real_options(list(options))
    if not asks_for_years(question, offered):
        return None
    known = years_with(items, question, total=total, today=today)
    if known is None:
        return None
    text = plain(without_hints(question)) or plain(question)
    if _YES_NO.search(text) and (m := _AT_LEAST.search(text)):
        # "Do you have 2+ years of experience in Java?" A No can end an application, so only the user says it.
        if known.years < float(m[1] or m[2]):
            return None
        if not offered:
            return "Yes", known.because
        yes = [o for o in offered if stance(o) == "yes"]
        return (yes[0], known.because) if len(yes) == 1 else None
    if offered:
        fits = years_choice(known.years, offered)
        return (fits[0], known.because) if len(fits) == 1 else None
    if _YES_NO.search(text):
        return None
    return (str(int(known.years)) if whole else f"{known.years:g}", known.because) if known.years >= 1 or not whole else None
