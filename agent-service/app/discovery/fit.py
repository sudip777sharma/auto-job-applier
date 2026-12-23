"""Which open jobs suit this user best. Used only to choose and order the list of found jobs.

A job's score (matching/engine.py) says how much of what it asks for is in the profile. Two postings can score
the same and be very different work: this adds what the user mostly works in, and what the title gives away.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from typing import Any

from app.discovery.facts import skills_in
from app.llm.tasks import JobAnalysis
from app.matching.engine import norm_skill

LANGUAGES = frozenset({"java", "python", "go", "c", "c++", "c#", "scala", "kotlin", "ruby", "php", "rust", "elixir", "swift", "javascript",
                       "typescript", "node.js"})
# Products with developers of their own. A title that names one is about that product.
_PRODUCTS = re.compile(r"\b(salesforce|netsuite|servicenow|sharepoint|o365|power ?(?:apps?|bi|automate)|sap|abap|workday|guidewire|pega|appian|mulesoft|"
                       r"databricks|snowflake|oracle (?:apps|ebs|fusion)|dynamics|magento|drupal|wordpress|mainframe|cobol|big data|etl|"
                       r"security|systems?|kernel|infra(?:structure)?|cloud|release|delivery|reliability|performance|identity|iam|it)\b", re.I)
_PLAIN_C = re.compile(r"(?:^|[-–(/,]\s*|\b(?:in|with)\s+)C(?=\s*(?:[),/]|$))")
_JUNIOR = re.compile(r"\b(?:associate|junior|jr\.?|i|1|sde[- ]?1|sde[- ]?i|entry[- ]level|early career)\b", re.I)
_MIDDLE = re.compile(r"\b(?:ii|2|sde[- ]?2|sde[- ]?ii|mid(?:[- ]level)?)\b", re.I)
ALWAYS = 8.0  # the user's own language is asked for
NEVER = 18.0  # other languages are asked for, and the user's isn't among them
PRODUCT = 15.0


def main_language(items: Iterable[dict[str, Any]]) -> str | None:
    """The language of the user's paid work: the one that the most lines of it name."""
    named: Counter[str] = Counter()
    for item in items:
        if item.get("kind") not in {"experience", "internship"}:
            continue
        weight = 2 if item.get("is_current") else 1
        for line in [*str(item.get("description") or "").splitlines(), *(item.get("skills") or [])]:
            named.update({s: weight for s in {norm_skill(x) for x in skills_in(line)} & LANGUAGES})
    return named.most_common(1)[0][0] if named else None


def _asked(facts: JobAnalysis, title: str) -> set[str]:
    return {norm_skill(part) for s in [*facts.required_skills, *skills_in(title)] for part in s.split(" or ")}


def adjust(score: float, facts: JobAnalysis, title: str, *, skills: set[str], main: str | None, years: float | None) -> float:
    asked = _asked(facts, title)
    mine = {norm_skill(s) for s in skills}
    if main and asked & LANGUAGES:
        score += ALWAYS if main in asked else -NEVER
    if ((p := _PRODUCTS.search(title)) and norm_skill(p[1]) not in mine) or (_PLAIN_C.search(title) and "c" not in mine):
        score -= PRODUCT
    if years is not None and facts.experience_min_years is None and facts.experience_max_years is None:
        # The posting gives no number of years; its title still says the level. (Unknown counted as half of 20 points.)
        if _JUNIOR.search(title):
            score += 8 if years <= 3 else -8
        elif _MIDDLE.search(title):
            score += 8 if 1.5 <= years <= 6 else -8
    return round(max(0.0, min(100.0, score)), 1)
