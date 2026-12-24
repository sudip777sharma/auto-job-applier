"""Everything the app remembers about the user, for the Memory page: each thing with where it came from and what it said before."""

from __future__ import annotations

from typing import Any

import psycopg

from app.profile.models import PERSONAL_KEYS, FactKey
from app.profile.public_pages import projects

# As a person would name them. "Asked for" is what the first form that needs it asks.
NAMES: dict[FactKey, str] = {
    FactKey.FULL_NAME: "Full name", FactKey.FIRST_NAME: "First name", FactKey.LAST_NAME: "Last name", FactKey.EMAIL: "Email", FactKey.PHONE: "Phone",
    FactKey.CURRENT_CITY: "City you live in", FactKey.STATE: "State", FactKey.COUNTRY: "Country", FactKey.POSTAL_CODE: "Postal code", FactKey.POSTAL_ADDRESS: "Address",
    FactKey.PREFERRED_LOCATIONS: "Cities you want to work in", FactKey.TOTAL_EXPERIENCE_YEARS: "Years of experience", FactKey.NOTICE_PERIOD_DAYS: "Notice period, in days",
    FactKey.SERVING_NOTICE: "Serving notice now", FactKey.LAST_WORKING_DAY: "Last working day", FactKey.CURRENT_COMPANY: "Current company", FactKey.CURRENT_TITLE: "Current job title",
    FactKey.CURRENT_CTC: "Current pay", FactKey.EXPECTED_CTC: "Expected pay", FactKey.SKILLS: "Skills", FactKey.HIGHEST_QUALIFICATION: "Highest qualification",
    FactKey.GRADUATION_YEAR: "Graduation year", FactKey.LINKEDIN_URL: "LinkedIn", FactKey.GITHUB_URL: "GitHub", FactKey.PORTFOLIO_URL: "Portfolio",
    FactKey.WILLING_TO_RELOCATE: "Willing to relocate", FactKey.OFFICE_WORK: "Fine with working from the office", FactKey.WORK_AUTHORIZATION: "Allowed to work in your country",
    FactKey.VISA_SPONSORSHIP: "Need visa sponsorship", FactKey.KNOWS_SOMEONE: "Know someone at the company", FactKey.OVER_18: "18 or older", FactKey.DATE_OF_BIRTH: "Date of birth",
    FactKey.GENDER: "Gender", FactKey.TRANSGENDER: "Transgender", FactKey.ETHNICITY: "Ethnicity", FactKey.HISPANIC_LATINO: "Hispanic or Latino", FactKey.VETERAN: "Veteran",
    FactKey.DISABILITY: "Disability", FactKey.SEXUAL_ORIENTATION: "Sexual orientation", FactKey.PRONOUNS: "Pronouns",
}
_ORDER = {k.value: i for i, k in enumerate(NAMES)}


def _said(value: Any) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, list):
        return ", ".join(map(str, value))
    return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)


def _where(source: str) -> str:
    text = source.lower()
    if text.startswith(("user:while_applying", "you, while applying")):
        return "You said it on a form"
    if text.startswith("user:memory page"):
        return "You set it here"
    if text.startswith("user:told claude"):
        return "You told Claude"
    if text.startswith("github:"):
        return "From your GitHub"
    if text.startswith("site:"):
        return "From your own site"
    return "You set it" if text.startswith("user:") else source


def everything(conn: psycopg.Connection) -> dict[str, Any]:
    before: dict[str, list[dict[str, Any]]] = {}
    for r in conn.execute("SELECT key, value, created_at, superseded_at FROM candidate_facts WHERE superseded_at IS NOT NULL ORDER BY id DESC").fetchall():
        before.setdefault(r["key"], []).append({"value": _said(r["value"]), "until": r["superseded_at"]})
    facts = []
    for r in conn.execute("SELECT key, value, status, source, created_at FROM candidate_facts WHERE superseded_at IS NULL").fetchall():
        if r["key"] not in _ORDER:
            continue
        now = _said(r["value"])
        facts.append({"key": r["key"], "name": NAMES[FactKey(r["key"])], "value": now, "where": _where(r["source"]), "since": r["created_at"],
                      "personal": r["key"] in {k.value for k in PERSONAL_KEYS}, "used": r["status"] in {"verified", "user_preference"},
                      "before": [b for b in before.get(r["key"], []) if b["value"] != now][:5]})
    facts.sort(key=lambda f: _ORDER[f["key"]])
    old: dict[str, list[dict[str, Any]]] = {}
    for r in conn.execute("SELECT question_norm, answer, replaced_at FROM answer_history ORDER BY id DESC").fetchall():
        old.setdefault(r["question_norm"], []).append({"value": r["answer"], "until": r["replaced_at"]})
    answers = [{"id": r["id"], "question": r["question"], "answer": r["answer"], "company": r["company"], "used": r["use_count"], "since": r["approved_at"],
                "by_app": r["source"] != "user", "before": old.get(r["question_norm"], [])[:5]}
               for r in conn.execute("SELECT id, question_norm, question, answer, company, use_count, approved_at, source FROM approved_answers ORDER BY approved_at DESC, id DESC").fetchall()]
    return {"facts": facts, "answers": answers, "projects": projects(conn)}
