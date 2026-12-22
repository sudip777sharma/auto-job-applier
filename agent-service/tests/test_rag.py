import os
import uuid

import psycopg
import pytest

from app.rag.chunk import chunk_blocks
from app.rag.embed import HashingEmbedder
from app.rag.extract import ExtractionError, extract_blocks
from app.rag.store import ingest_document, retrieve
from app.storage import repository as repo
from tests.docs_fixtures import RESUME_LINES, write_docx, write_pdf

DSN = os.environ.get("AJA_TEST_DATABASE_URL")


def test_pdf_extraction_and_sections(tmp_path):
    blocks = extract_blocks(write_pdf(tmp_path / "r.pdf", RESUME_LINES))
    sections = {b.section for b in blocks if not b.is_heading}
    assert {"Experience", "Projects", "Skills", "Education"} <= sections
    assert all(b.page == 1 for b in blocks)


def test_docx_extraction_uses_heading_styles(tmp_path):
    blocks = extract_blocks(write_docx(tmp_path / "r.docx", RESUME_LINES))
    projects = [b.text for b in blocks if b.section == "Projects" and not b.is_heading]
    assert projects and projects[0].startswith("InterviewPrep")


def test_chunks_never_cross_sections(tmp_path):
    chunks = chunk_blocks(extract_blocks(write_pdf(tmp_path / "r.pdf", RESUME_LINES)), max_chars=120)
    for c in chunks:
        assert "B.Tech" not in c.text or c.section == "Education"
    assert len({c.ordinal for c in chunks}) == len(chunks)


def test_empty_and_unsupported_files_rejected(tmp_path):
    (tmp_path / "x.exe").write_bytes(b"MZ")
    with pytest.raises(ExtractionError):
        extract_blocks(tmp_path / "x.exe")
    (tmp_path / "blank.txt").write_text("   \n")
    with pytest.raises(ExtractionError):
        extract_blocks(tmp_path / "blank.txt")


@pytest.fixture
def conn():
    if not DSN:
        pytest.skip("set AJA_TEST_DATABASE_URL")
    schema = f"t_{uuid.uuid4().hex[:10]}"
    admin = psycopg.connect(DSN, autocommit=True)
    admin.execute(f"CREATE SCHEMA {schema}")
    c = repo.connect(DSN)
    c.execute(f"SET search_path TO {schema}, public")
    c.commit()
    repo.migrate(c)
    yield c
    c.close()
    admin.execute(f"DROP SCHEMA {schema} CASCADE")
    admin.close()


def test_ingest_preserves_original_and_dedups(conn, tmp_path):
    src = write_pdf(tmp_path / "resume.pdf", RESUME_LINES)
    original = src.read_bytes()
    store = tmp_path / "store"
    first = ingest_document(conn, src, kind="resume", title="Backend resume", store_root=store,
                            embedder=HashingEmbedder())
    again = ingest_document(conn, src, kind="resume", title="Backend resume", store_root=store)
    assert first.chunks > 0 and first.embedded and again.duplicate and again.document_id == first.document_id
    assert src.read_bytes() == original
    stored = next(store.iterdir())
    assert stored.read_bytes() == original
    assert stored.stat().st_mode & 0o222 == 0  # stored copy is read-only


def test_new_file_same_title_is_new_version(conn, tmp_path):
    store = tmp_path / "store"
    a = ingest_document(conn, write_pdf(tmp_path / "a.pdf", RESUME_LINES), kind="resume", title="CV", store_root=store)
    b = ingest_document(conn, write_pdf(tmp_path / "b.pdf", RESUME_LINES + ["Docker certified"]), kind="resume",
                        title="CV", store_root=store)
    assert (a.version, b.version) == (1, 2)


@pytest.mark.parametrize("with_embedder", [False, True])
def test_retrieval_cites_source(conn, tmp_path, with_embedder):
    emb = HashingEmbedder() if with_embedder else None
    ingest_document(conn, write_pdf(tmp_path / "r.pdf", RESUME_LINES), kind="resume", title="Backend resume",
                    store_root=tmp_path / "s", embedder=emb)
    hits, stats = retrieve(conn, "Kafka experience", embedder=emb, k=3)
    assert hits, stats
    assert any("Kafka" in h.text for h in hits)
    top = hits[0]
    assert top.document_title == "Backend resume" and top.page == 1 and top.section
    assert "Backend resume v1" in top.citation()
    assert stats.mode.startswith("hybrid") if with_embedder else stats.mode == "keyword"


def test_retrieval_filters_by_kind_and_handles_no_match(conn, tmp_path):
    ingest_document(conn, write_pdf(tmp_path / "r.pdf", RESUME_LINES), kind="resume", title="R",
                    store_root=tmp_path / "s")
    assert retrieve(conn, "Kafka", kinds=["certification"])[0] == []
    assert retrieve(conn, "quantum chromodynamics")[0] == []
