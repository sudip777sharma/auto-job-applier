"""Runs against a real PostgreSQL when AJA_TEST_DATABASE_URL is set; skipped otherwise.

Each test gets a fresh schema so runs don't depend on each other.
"""

import os
import uuid

import psycopg
import pytest

from app.profile.models import FactKey, FactStatus
from app.storage import repository as repo
from tests.conftest import fact

DSN = os.environ.get("AJA_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="set AJA_TEST_DATABASE_URL to run PostgreSQL tests")


@pytest.fixture
def conn():
    schema = f"t_{uuid.uuid4().hex[:10]}"
    admin = psycopg.connect(DSN, autocommit=True)
    admin.execute(f"CREATE SCHEMA {schema}")
    c = repo.connect(DSN)
    c.execute(f"SET search_path TO {schema}, public")
    c.commit()
    assert repo.migrate(c) == ["001_core.sql", "002_product.sql"]
    yield c
    c.close()
    admin.execute(f"DROP SCHEMA {schema} CASCADE")
    admin.close()


def test_migrate_is_idempotent(conn):
    assert repo.migrate(conn) == []


def test_fact_history_and_current_value(conn):
    repo.save_fact(conn, fact(FactKey.NOTICE_PERIOD_DAYS, 90))
    repo.save_fact(conn, fact(FactKey.NOTICE_PERIOD_DAYS, 60))
    repo.save_fact(conn, fact(FactKey.SKILLS, ["Java", "SQL"]))
    repo.save_fact(conn, fact(FactKey.EMAIL, "maybe@example.com", FactStatus.INFERRED))
    profile = repo.load_profile(conn)
    assert profile.get(FactKey.NOTICE_PERIOD_DAYS).value == 60
    assert profile.get(FactKey.SKILLS).value == ["Java", "SQL"]
    assert profile.fillable(FactKey.EMAIL) is None
    history = repo.fact_history(conn, FactKey.NOTICE_PERIOD_DAYS)
    assert [h["value"] for h in history] == [90, 60] and history[0]["superseded_at"] is not None


def test_same_job_twice_is_refused(conn):
    job = repo.upsert_job(conn, source="naukri", source_job_id="123", url="https://www.naukri.com/job/123",
                          company="Acme Technologies Pvt Ltd", title="Java Developer", location="Pune")
    repo.start_application(conn, task_id="t1", job_id=job)
    with pytest.raises(repo.DuplicateApplication):
        repo.start_application(conn, task_id="t2", job_id=job)


def test_same_role_on_another_site_is_refused(conn):
    a = repo.upsert_job(conn, source="naukri", source_job_id="1", url="https://naukri.com/1",
                        company="Acme Technologies Pvt Ltd", title="Java Developer", location="Pune")
    b = repo.upsert_job(conn, source="company_site", source_job_id="https://acme.example/jobs/9",
                        url="https://acme.example/jobs/9", company="ACME", title="Java  Developer", location="pune")
    repo.start_application(conn, task_id="t1", job_id=a)
    with pytest.raises(repo.DuplicateApplication):
        repo.start_application(conn, task_id="t2", job_id=b)


def test_cancelled_application_can_be_retried(conn):
    job = repo.upsert_job(conn, source="manual", source_job_id="x", url="https://x.example", company="X", title="Y")
    repo.start_application(conn, task_id="t1", job_id=job)
    repo.set_status(conn, "t1", "cancelled")
    repo.start_application(conn, task_id="t2", job_id=job)


def test_audit_trail_is_append_only(conn):
    repo.append_event(conn, "t1", "filled", {"fields": 7})
    assert [e["kind"] for e in repo.events(conn, "t1")] == ["filled"]
    with pytest.raises(psycopg.errors.RaiseException):
        conn.execute("DELETE FROM audit_events")
    conn.rollback()


def test_submitted_sets_timestamp(conn):
    job = repo.upsert_job(conn, source="manual", source_job_id="s", url="https://s.example", company="S", title="T")
    repo.start_application(conn, task_id="t1", job_id=job)
    repo.set_status(conn, "t1", "submitted")
    row = conn.execute("SELECT status, submitted_at FROM applications WHERE task_id = 't1'").fetchone()
    assert row["status"] == "submitted" and row["submitted_at"] is not None
