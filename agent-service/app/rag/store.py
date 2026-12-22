"""Document ingestion into PostgreSQL and hybrid retrieval.

Ingestion copies the original file into a controlled store under its SHA-256
(never modifying it), extracts and chunks text, and embeds chunks when an
embedder is available. Retrieval fuses full-text and vector rankings with
reciprocal rank fusion; with no embedder it is keyword-only, and with no
pgvector it computes cosine similarity in Python over the stored arrays.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

import psycopg

from app.rag.chunk import chunk_blocks
from app.rag.embed import Embedder, EmbeddingUnavailable, cosine
from app.rag.extract import SUPPORTED, ExtractionError, extract_blocks
from app.storage.repository import has_pgvector

log = logging.getLogger(__name__)

DOCUMENT_KINDS = frozenset({"resume", "project", "experience", "certification", "answer", "other"})
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class IngestResult:
    document_id: int
    chunks: int
    embedded: bool
    duplicate: bool
    version: int


@dataclass(frozen=True, slots=True)
class Evidence:
    chunk_id: int
    document_id: int
    document_title: str
    document_kind: str
    version: int
    section: str
    page: int | None
    text: str
    score: float
    keyword_rank: int | None = None
    vector_rank: int | None = None

    def citation(self) -> str:
        where = f", page {self.page}" if self.page else ""
        section = f", {self.section}" if self.section else ""
        return f"{self.document_title} v{self.version}{section}{where}"


@dataclass(slots=True)
class RetrievalStats:
    seconds: float = 0.0
    mode: str = "keyword"
    candidates: int = 0
    notes: list[str] = field(default_factory=list)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 16), b""):
            h.update(block)
    return h.hexdigest()


def ingest_document(conn: psycopg.Connection, source: Path, *, kind: str, title: str, store_root: Path,
                    embedder: Embedder | None = None, parent_id: int | None = None) -> IngestResult:
    if kind not in DOCUMENT_KINDS:
        raise ExtractionError(f"Unknown document kind {kind!r}")
    source = source.resolve(strict=True)
    if not source.is_file() or source.suffix.lower() not in SUPPORTED:
        raise ExtractionError("Not a supported document file", detail={"name": source.name})
    size = source.stat().st_size
    if size == 0 or size > MAX_DOCUMENT_BYTES:
        raise ExtractionError("Document is empty or larger than 10 MB", detail={"bytes": size})

    digest = _sha256(source)
    existing = conn.execute("SELECT id, version FROM documents WHERE sha256 = %s", (digest,)).fetchone()
    if existing:
        n = conn.execute("SELECT count(*) AS n FROM chunks WHERE document_id = %s", (existing["id"],)).fetchone()["n"]
        return IngestResult(existing["id"], n, False, True, existing["version"])

    blocks = extract_blocks(source)  # fails before anything is written
    chunks = chunk_blocks(blocks)

    store_root.mkdir(parents=True, exist_ok=True)
    stored = store_root / f"{digest}{source.suffix.lower()}"
    if not stored.exists():
        shutil.copy2(source, stored)
        stored.chmod(0o444)  # originals are read-only on disk too

    vectors: list[list[float]] | None = None
    if embedder is not None:
        try:
            vectors = embedder.embed([f"{c.section}\n{c.text}" for c in chunks])
        except EmbeddingUnavailable as exc:
            log.warning("Embedding skipped, keyword search only: %s", exc)

    vector_col = has_pgvector(conn)
    with conn.transaction():
        prev = conn.execute("SELECT max(version) AS v FROM documents WHERE kind = %s AND title = %s",
                            (kind, title)).fetchone()
        version = (prev["v"] or 0) + 1
        doc = conn.execute(
            """INSERT INTO documents (kind, title, original_name, stored_path, sha256, mime, version, parent_id, is_original)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (kind, title, source.name, str(stored), digest, SUPPORTED[source.suffix.lower()], version, parent_id,
             parent_id is None),
        ).fetchone()
        for c, vec in zip(chunks, vectors or [None] * len(chunks)):
            if vec is not None and vector_col:
                conn.execute(
                    """INSERT INTO chunks (document_id, ordinal, section, page, text, embedding, embedding_model, embedding_vec)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s::vector)""",
                    (doc["id"], c.ordinal, c.section, c.page, c.text, vec, embedder.model, str(vec)),
                )
            else:
                conn.execute(
                    """INSERT INTO chunks (document_id, ordinal, section, page, text, embedding, embedding_model)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                    (doc["id"], c.ordinal, c.section, c.page, c.text, vec, embedder.model if vec else None),
                )
    return IngestResult(doc["id"], len(chunks), vectors is not None, False, version)


def embed_missing(conn: psycopg.Connection, embedder: Embedder, *, batch: int = 32) -> int:
    """Embed chunks stored without a vector, or with another model's vector. Returns how many.

    A document uploaded before the embedding model was installed was stored with keyword
    search only and never looked at again; meaning search then never found it.
    """
    vector_col = has_pgvector(conn)
    done = 0
    while True:
        rows = conn.execute("""SELECT id, section, text FROM chunks
                               WHERE embedding IS NULL OR embedding_model IS DISTINCT FROM %s
                               ORDER BY id LIMIT %s""", (embedder.model, batch)).fetchall()
        if not rows:
            return done
        try:
            vectors = embedder.embed([f"{r['section']}\n{r['text']}" for r in rows])
        except EmbeddingUnavailable as exc:
            log.warning("Embedding paused after %d chunks: %s", done, exc)
            conn.rollback()
            return done
        with conn.transaction():
            for r, vec in zip(rows, vectors):
                if vector_col:
                    conn.execute("UPDATE chunks SET embedding = %s, embedding_model = %s, embedding_vec = %s::vector "
                                 "WHERE id = %s", (vec, embedder.model, str(vec), r["id"]))
                else:
                    conn.execute("UPDATE chunks SET embedding = %s, embedding_model = %s WHERE id = %s",
                                 (vec, embedder.model, r["id"]))
        done += len(rows)


_SELECT = """SELECT c.id, c.document_id, c.section, c.page, c.text, d.title, d.kind, d.version
             FROM chunks c JOIN documents d ON d.id = c.document_id
             WHERE NOT d.archived AND (%(kinds)s::text[] IS NULL OR d.kind = ANY(%(kinds)s))"""


def retrieve(conn: psycopg.Connection, query: str, *, embedder: Embedder | None = None, k: int = 6,
             kinds: list[str] | None = None, candidates: int = 30) -> tuple[list[Evidence], RetrievalStats]:
    started = time.perf_counter()
    stats = RetrievalStats()
    params = {"q": query, "kinds": kinds, "n": candidates}

    keyword = conn.execute(
        _SELECT + """ AND c.tsv @@ websearch_to_tsquery('english', %(q)s)
           ORDER BY ts_rank_cd(c.tsv, websearch_to_tsquery('english', %(q)s)) DESC LIMIT %(n)s""",
        params,
    ).fetchall()
    if not keyword:
        # websearch syntax requires all terms; fall back to any-term matching.
        terms = [t for t in "".join(ch if ch.isalnum() else " " for ch in query).split() if len(t) > 2]
        if terms:
            params["oq"] = " | ".join(terms)
            keyword = conn.execute(
                _SELECT + """ AND c.tsv @@ to_tsquery('english', %(oq)s)
                   ORDER BY ts_rank_cd(c.tsv, to_tsquery('english', %(oq)s)) DESC LIMIT %(n)s""",
                params,
            ).fetchall()

    vector: list[dict] = []
    if embedder is not None:
        try:
            qvec = embedder.embed([query])[0]
            if has_pgvector(conn):
                params["v"] = str(qvec)
                params["m"] = embedder.model
                vector = conn.execute(
                    _SELECT + """ AND c.embedding_vec IS NOT NULL AND c.embedding_model = %(m)s
                       ORDER BY c.embedding_vec <=> %(v)s::vector LIMIT %(n)s""",
                    params,
                ).fetchall()
                stats.mode = "hybrid-pgvector"
            else:
                rows = conn.execute(_SELECT + " AND c.embedding IS NOT NULL AND c.embedding_model = %(m)s",
                                    {**params, "m": embedder.model}).fetchall()
                sel = conn.execute("SELECT id, embedding FROM chunks WHERE id = ANY(%s)",
                                   ([r["id"] for r in rows],)).fetchall()
                emb = {r["id"]: r["embedding"] for r in sel}
                rows.sort(key=lambda r: cosine(qvec, emb[r["id"]]), reverse=True)
                vector = rows[:candidates]
                stats.mode = "hybrid-python-cosine"
        except EmbeddingUnavailable as exc:
            stats.notes.append(f"vector search skipped: {exc}")

    fused: dict[int, dict] = {}
    for rank, row in enumerate(keyword, start=1):
        fused.setdefault(row["id"], {"row": row, "score": 0.0, "kr": None, "vr": None})
        fused[row["id"]]["score"] += 1.0 / (60 + rank)
        fused[row["id"]]["kr"] = rank
    for rank, row in enumerate(vector, start=1):
        fused.setdefault(row["id"], {"row": row, "score": 0.0, "kr": None, "vr": None})
        fused[row["id"]]["score"] += 1.0 / (60 + rank)
        fused[row["id"]]["vr"] = rank

    ranked = sorted(fused.values(), key=lambda x: x["score"], reverse=True)[:k]
    stats.candidates = len(fused)
    stats.seconds = time.perf_counter() - started
    return [
        Evidence(chunk_id=x["row"]["id"], document_id=x["row"]["document_id"], document_title=x["row"]["title"],
                 document_kind=x["row"]["kind"], version=x["row"]["version"], section=x["row"]["section"],
                 page=x["row"]["page"], text=x["row"]["text"], score=round(x["score"], 5),
                 keyword_rank=x["kr"], vector_rank=x["vr"])
        for x in ranked
    ], stats
