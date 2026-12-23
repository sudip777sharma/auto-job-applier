"""Structured profile items, preference memory (memory A) and approved answers.

Preference memory and procedural skills (app/skills) are deliberately in
separate tables and modules: a preference changes what the agent recommends,
a skill changes how it operates a website.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Literal

import psycopg
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from app.profile.models import FactStatus

ItemKind = Literal["experience", "project", "education", "certification", "link"]


class ProfileItem(BaseModel):
    id: int | None = None
    kind: ItemKind
    title: str = Field(min_length=1, max_length=200)
    organization: str = Field(default="", max_length=200)
    start_date: date | None = None
    end_date: date | None = None
    is_current: bool = False
    description: str = Field(default="", max_length=4000)
    skills: list[str] = Field(default_factory=list, max_length=50)
    url: str | None = None
    status: FactStatus
    source: str = Field(min_length=1)
    confidence: float | None = Field(default=None, ge=0, le=1)
    document_id: int | None = None

    @field_validator("end_date")
    @classmethod
    def _order(cls, v: date | None, info) -> date | None:
        start = info.data.get("start_date")
        if v and start and v < start:
            raise ValueError("end_date is before start_date")
        return v


def save_item(conn: psycopg.Connection, item: ProfileItem) -> int:
    values = (item.kind, item.title, item.organization, item.start_date, item.end_date, item.is_current,
              item.description, item.skills, item.url, item.status.value, item.source, item.confidence, item.document_id)
    if item.id is None:
        row = conn.execute(
            """INSERT INTO profile_items (kind, title, organization, start_date, end_date, is_current, description,
                   skills, url, status, source, confidence, document_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""", values).fetchone()
    else:
        row = conn.execute(
            """UPDATE profile_items SET kind=%s, title=%s, organization=%s, start_date=%s, end_date=%s, is_current=%s,
                   description=%s, skills=%s, url=%s, status=%s, source=%s, confidence=%s, document_id=%s,
                   updated_at=now() WHERE id=%s RETURNING id""", values + (item.id,)).fetchone()
    conn.commit()
    return int(row["id"])


def list_items(conn: psycopg.Connection, kind: str | None = None, *, usable_only: bool = False) -> list[ProfileItem]:
    rows = conn.execute(
        "SELECT * FROM profile_items WHERE (%s::text IS NULL OR kind = %s) ORDER BY kind, start_date DESC NULLS LAST, id",
        (kind, kind)).fetchall()
    items = [ProfileItem(**{k: r[k] for k in ProfileItem.model_fields if k in r}) for r in rows]
    if usable_only:
        items = [i for i in items if i.status in (FactStatus.VERIFIED, FactStatus.USER_PREFERENCE)]
    return items


def delete_item(conn: psycopg.Connection, item_id: int) -> None:
    conn.execute("DELETE FROM profile_items WHERE id = %s", (item_id,))
    conn.commit()


def verified_skills(conn: psycopg.Connection) -> set[str]:
    """Skills the user verified: the skills fact plus skills on verified items."""
    skills: set[str] = set()
    row = conn.execute("SELECT value, status FROM candidate_facts WHERE key='skills' AND superseded_at IS NULL").fetchone()
    if row and row["status"] == "verified" and isinstance(row["value"], list):
        skills |= {s.strip().lower() for s in row["value"]}
    for r in conn.execute("SELECT skills FROM profile_items WHERE status = 'verified'").fetchall():
        skills |= {s.strip().lower() for s in r["skills"]}
    return {s for s in skills if s}


# ----------------------------------------------------------------------------- memory A


PREFERENCE_KEYS = frozenset({
    "target_titles", "preferred_companies", "avoid_companies", "preferred_locations", "work_mode",
    "salary_expectation", "employment_types", "resume_preference", "answer_style", "daily_application_cap",
    "min_match_score", "tailor_resume",
})


def set_preference(conn: psycopg.Connection, key: str, value: Any, origin: str = "user") -> None:
    if key not in PREFERENCE_KEYS:
        raise ValueError(f"unknown preference {key!r}")
    with conn.transaction():
        conn.execute("UPDATE preferences SET deleted_at = now() WHERE key = %s AND deleted_at IS NULL", (key,))
        conn.execute("INSERT INTO preferences (key, value, origin) VALUES (%s, %s, %s)", (key, Jsonb(value), origin))


def forget_preference(conn: psycopg.Connection, key: str) -> None:
    conn.execute("UPDATE preferences SET deleted_at = now() WHERE key = %s AND deleted_at IS NULL", (key,))
    conn.commit()


def preferences(conn: psycopg.Connection) -> dict[str, Any]:
    rows = conn.execute("SELECT key, value FROM preferences WHERE deleted_at IS NULL").fetchall()
    return {r["key"]: r["value"] for r in rows}


# ----------------------------------------------------------------------------- approved answers


def normalize_question(q: str) -> str:
    q = re.sub(r"[^a-z0-9 ]", " ", q.lower())
    return re.sub(r"\s+", " ", q).strip()


def approve_answer(conn: psycopg.Connection, question: str, answer: str, evidence: list[dict]) -> None:
    conn.execute(
        """INSERT INTO approved_answers (question_norm, question, answer, evidence) VALUES (%s, %s, %s, %s)
           ON CONFLICT (question_norm) DO UPDATE SET answer = EXCLUDED.answer, evidence = EXCLUDED.evidence,
               approved_at = now()""",
        (normalize_question(question), question, answer, Jsonb(evidence)))
    conn.commit()


def has_approved_answer(conn: psycopg.Connection, question: str) -> bool:
    """Is there one, without counting it as used."""
    return conn.execute("SELECT 1 FROM approved_answers WHERE question_norm = %s",
                        (normalize_question(question),)).fetchone() is not None


def find_approved_answer(conn: psycopg.Connection, question: str) -> dict | None:
    row = conn.execute("SELECT id, answer, evidence FROM approved_answers WHERE question_norm = %s",
                       (normalize_question(question),)).fetchone()
    if row:
        conn.execute("UPDATE approved_answers SET use_count = use_count + 1 WHERE id = %s", (row["id"],))
        conn.commit()
    return row
