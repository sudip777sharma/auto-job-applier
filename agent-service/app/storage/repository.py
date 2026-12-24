"""PostgreSQL persistence for facts, jobs, applications and the audit trail.

Plain SQL through psycopg 3: the schema is small and the queries matter
(partial unique indexes do the deduplication), so an ORM would hide more than
it saves.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from importlib import resources
from typing import Any

import logging

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.core.errors import AgentError
from app.profile.models import CandidateFact, CandidateProfile, FactKey, FactStatus

log = logging.getLogger(__name__)
MIGRATIONS = ("001_core.sql", "002_product.sql", "003_autopilot.sql", "004_next_approvals.sql",
              "005_skill_obstacles.sql", "006_found_jobs.sql", "007_memory.sql", "008_postings.sql")
_LOCK_ID = 0x41_4A_41  # 'AJA': serializes concurrent migrators


class DuplicateApplication(AgentError):
    code = "duplicate_application"


def canonical_job_key(company: str, title: str, location: str) -> str:
    """Same role on two job boards -> same key. Deliberately coarse."""

    def norm(s: str) -> str:
        s = s.lower()
        s = re.sub(r"\b(pvt|private|ltd|limited|inc|llp|technologies|technology|solutions|india)\b", " ", s)
        return re.sub(r"[^a-z0-9]+", " ", s).strip()

    raw = "|".join(norm(x) for x in (company, title, location))
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def connect(dsn: str) -> psycopg.Connection:
    return psycopg.connect(dsn, row_factory=dict_row, connect_timeout=5)


def migrate(conn: psycopg.Connection) -> list[str]:
    applied: list[str] = []
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_ID,))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        done = {r["name"] for r in conn.execute("SELECT name FROM schema_migrations").fetchall()}
        for name in MIGRATIONS:
            if name in done:
                continue
            sql = resources.files("app.storage.migrations").joinpath(name).read_text(encoding="utf-8")
            conn.execute(sql)
            conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (name,))
            applied.append(name)
    _enable_pgvector(conn)
    conn.commit()  # never leave an implicit transaction (and its locks) open after migrating
    return applied


def _enable_pgvector(conn: psycopg.Connection) -> bool:
    """Add a pgvector column when the extension is available; keep going without it.

    Creating the extension needs privileges the app role may not have, so
    failure here is expected on some installs. Retrieval then falls back to
    cosine similarity over the portable REAL[] column.
    """
    try:
        with conn.transaction():
            conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    except psycopg.Error:
        pass
    if not has_pgvector(conn):
        conn.commit()
        return False
    exists = conn.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
        "AND table_name = 'chunks' AND column_name = 'embedding_vec'").fetchone()
    conn.commit()
    if not exists:
        # ALTER TABLE takes an exclusive lock even with IF NOT EXISTS, so only run it when needed.
        with conn.transaction():
            conn.execute("ALTER TABLE chunks ADD COLUMN embedding_vec vector")
    return True


def has_pgvector(conn: psycopg.Connection) -> bool:
    row = conn.execute("SELECT to_regtype('vector') IS NOT NULL AS ok").fetchone()
    return bool(row and row["ok"])


# ----------------------------------------------------------------------------- facts


def save_fact(conn: psycopg.Connection, fact: CandidateFact) -> None:
    """Store a fact; the previous value for the key is kept as history."""
    with conn.transaction():
        conn.execute(
            "UPDATE candidate_facts SET superseded_at = now() WHERE key = %s AND superseded_at IS NULL",
            (fact.key.value,),
        )
        conn.execute(
            "INSERT INTO candidate_facts (key, value, status, source, created_at) VALUES (%s, %s, %s, %s, %s)",
            (fact.key.value, Jsonb(fact.value), fact.status.value, fact.source, fact.updated_at),
        )


def load_profile(conn: psycopg.Connection) -> CandidateProfile:
    rows = conn.execute(
        "SELECT key, value, status, source, created_at FROM candidate_facts WHERE superseded_at IS NULL"
    ).fetchall()
    facts = []
    for r in rows:
        try:
            key = FactKey(r["key"])
        except ValueError:
            continue  # a key from a newer version of the app; ignore rather than crash
        try:
            facts.append(CandidateFact(key=key, value=r["value"], status=FactStatus(r["status"]), source=r["source"],
                                       updated_at=r["created_at"]))
        except ValueError as exc:  # saved by an older version that didn't check; never filled, asked instead
            log.warning("ignoring stored %s: %s", key.value, exc)
    if not any(f.key is FactKey.PREFERRED_LOCATIONS for f in facts):  # the cities chosen for the job search are the same cities
        row = conn.execute("SELECT value, created_at FROM preferences WHERE key = 'preferred_locations' AND deleted_at IS NULL").fetchone()
        if row and isinstance(row["value"], list) and row["value"]:
            facts.append(CandidateFact(key=FactKey.PREFERRED_LOCATIONS, value=[str(x) for x in row["value"]], status=FactStatus.USER_PREFERENCE, source="user:search", updated_at=row["created_at"]))
    return CandidateProfile.from_facts(facts)


def fact_history(conn: psycopg.Connection, key: FactKey) -> list[dict[str, Any]]:
    return conn.execute(
        "SELECT value, status, source, created_at, superseded_at FROM candidate_facts WHERE key = %s ORDER BY id",
        (key.value,),
    ).fetchall()


# ------------------------------------------------------------------------ jobs / apps


def upsert_job(conn: psycopg.Connection, *, source: str, source_job_id: str, url: str, company: str, title: str,
               location: str = "", description: str | None = None) -> int:
    key = canonical_job_key(company, title, location)
    row = conn.execute(
        """
        INSERT INTO jobs (source, source_job_id, url, company, title, location, canonical_key, description)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (source, source_job_id) DO UPDATE
            SET url = EXCLUDED.url, description = COALESCE(EXCLUDED.description, jobs.description)
        RETURNING id
        """,
        (source, source_job_id, url, company, title, location, key, description),
    ).fetchone()
    conn.commit()
    return int(row["id"])


def start_application(conn: psycopg.Connection, *, task_id: str, job_id: int) -> int:
    """Create an application row, refusing duplicates.

    Checks two things: the same job row (enforced by a unique index, so two
    processes can't race past it) and the same role listed on another site
    (same canonical key), which needs a query.
    """
    with conn.transaction():
        twin = conn.execute(
            """
            SELECT a.task_id, j.source, a.status FROM applications a JOIN jobs j ON j.id = a.job_id
            WHERE j.canonical_key = (SELECT canonical_key FROM jobs WHERE id = %s)
              AND a.job_id <> %s AND a.status NOT IN ('cancelled', 'failed', 'withdrawn')
            LIMIT 1
            """,
            (job_id, job_id),
        ).fetchone()
        if twin:
            raise DuplicateApplication("Same role already has an application from another source", detail=dict(twin))
        try:
            row = conn.execute(
                "INSERT INTO applications (task_id, job_id, status) VALUES (%s, %s, 'preparing') RETURNING id",
                (task_id, job_id),
            ).fetchone()
        except psycopg.errors.UniqueViolation as exc:
            raise DuplicateApplication("This job already has a live or submitted application",
                                       detail={"job_id": job_id}) from exc
    return int(row["id"])


_STATUS_FROM_WORKFLOW = {
    "opened": "preparing", "filled": "preparing", "answered": "preparing", "waiting_user": "waiting_user",
    "awaiting_approval": "ready_for_review", "approved": "ready_for_review", "submitted": "submitted",
    "submitted_unconfirmed": "submitted_unconfirmed", "cancelled": "cancelled", "stuck": "stuck",
    "changed_since_review": "preparing", "step_advanced": "preparing",
    # Waiting for the user, not failed: a Next the agent wouldn't press, a send the barrier stopped,
    # a page that didn't load, the user taking control. And work in progress after those.
    "next_refused": "waiting_user", "send_blocked": "waiting_user", "page_not_loaded": "waiting_user",
    "closed": "failed", "human_check": "waiting_user", "site_code": "waiting_user", "site_unclear": "waiting_user", "own_chrome": "waiting_user", "to_your_chrome": "waiting_user", "refused_by_site": "failed", "not_sent": "failed", "paused": "waiting_user", "resumed": "preparing", "skill_ran": "preparing", "editing": "preparing",
}
TRACKER_STATUSES = frozenset({
    "shortlisted", "preparing", "waiting_user", "ready_for_review", "submitted", "submitted_unconfirmed",
    "interview", "offer", "rejected", "withdrawn", "cancelled", "stuck", "failed",
})


def set_status(conn: psycopg.Connection, task_id: str, workflow_status: str) -> None:
    """Map a workflow status (or a tracker status set by the user) onto the tracker."""
    status = workflow_status if workflow_status in TRACKER_STATUSES else _STATUS_FROM_WORKFLOW.get(workflow_status, "failed")
    conn.execute(
        """
        UPDATE applications SET status = %s, updated_at = now(),
               submitted_at = CASE WHEN %s IN ('submitted', 'submitted_unconfirmed') THEN now() ELSE submitted_at END
        WHERE task_id = %s
        """,
        (status, status, task_id),
    )
    conn.commit()


def append_event(conn: psycopg.Connection, task_id: str, kind: str, data: dict[str, Any] | None = None,
                 at: datetime | None = None) -> None:
    conn.execute(
        "INSERT INTO audit_events (task_id, kind, data, at) VALUES (%s, %s, %s, COALESCE(%s, now()))",
        (task_id, kind, Jsonb(data or {}), at),
    )
    conn.commit()


def events(conn: psycopg.Connection, task_id: str) -> list[dict[str, Any]]:
    return conn.execute("SELECT kind, data, at FROM audit_events WHERE task_id = %s ORDER BY id", (task_id,)).fetchall()
