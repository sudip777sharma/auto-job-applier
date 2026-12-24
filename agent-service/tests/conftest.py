from __future__ import annotations

from pathlib import Path

import pytest

from app.browser.gateway import BrowserGateway, GatewayConfig
from app.profile.models import CandidateFact, CandidateProfile, FactKey, FactStatus
from tests.fakes import FakeMcp, application_page

SYNTHETIC = "user:synthetic-test"


def fact(key: FactKey, value, status: FactStatus = FactStatus.VERIFIED) -> CandidateFact:
    return CandidateFact(key=key, value=value, status=status, source=SYNTHETIC)


@pytest.fixture
def profile() -> CandidateProfile:
    """Synthetic candidate. Never real personal data in tests."""
    return CandidateProfile.from_facts([
        fact(FactKey.FULL_NAME, "Demo Candidate"),
        fact(FactKey.EMAIL, "candidate@example.com"),
        fact(FactKey.PHONE, "+91 90000 00001"),
        fact(FactKey.TOTAL_EXPERIENCE_YEARS, 2.4),
        fact(FactKey.PREFERRED_LOCATIONS, ["Bengaluru", "Pune"], FactStatus.USER_PREFERENCE),
        fact(FactKey.SKILLS, ["Java", "Spring Boot", "SQL"]),
        fact(FactKey.NOTICE_PERIOD_DAYS, 60),
        fact(FactKey.EXPECTED_CTC, "12"),
        fact(FactKey.WILLING_TO_RELOCATE, True, FactStatus.USER_PREFERENCE),
    ])


@pytest.fixture(autouse=True)
def isolated_state_dir(tmp_path: Path, monkeypatch):
    """Keep the submit ledger and other durable state out of the repository during tests."""
    from app.config import get_settings

    monkeypatch.setenv("AJA_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("AJA_CHROME_EXTENSION_DIR", str(tmp_path / "chrome-extension"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def upload_root(tmp_path: Path) -> Path:
    root = tmp_path / "uploads"
    root.mkdir()
    (root / "resume.pdf").write_bytes(b"%PDF-1.4 synthetic")
    return root


@pytest.fixture
def fake_mcp() -> FakeMcp:
    return FakeMcp(application_page())


@pytest.fixture
async def gateway(fake_mcp: FakeMcp, upload_root: Path) -> BrowserGateway:
    gw = BrowserGateway(
        fake_mcp,
        GatewayConfig(
            allowed_hosts=frozenset({"127.0.0.1", "localhost"}),
            upload_root=upload_root,
            upload_extensions=frozenset({".pdf"}),
            upload_max_bytes=1024 * 1024,
        ),
    )
    await gw.connect()
    return gw


import os  # noqa: E402
import uuid  # noqa: E402

PG_DSN = os.environ.get("AJA_TEST_DATABASE_URL")


@pytest.fixture
def pg():
    """A migrated, throwaway schema on the test PostgreSQL. Skips without one."""
    if not PG_DSN:
        pytest.skip("set AJA_TEST_DATABASE_URL to run PostgreSQL tests")
    import psycopg

    from app.storage import repository as repo

    schema = f"t_{uuid.uuid4().hex[:10]}"
    admin = psycopg.connect(PG_DSN, autocommit=True)
    admin.execute(f"CREATE SCHEMA {schema}")
    conn = repo.connect(PG_DSN)
    conn.execute(f"SET search_path TO {schema}, public")
    conn.commit()
    repo.migrate(conn)
    yield conn
    conn.close()
    admin.execute(f"DROP SCHEMA {schema} CASCADE")
    admin.close()
