"""Find open jobs that fit the user, by itself: read the public feeds, keep what fits, score it, best first.

No model and no browser: rules read each posting (facts.py) and the matcher scores it from the user's
verified profile, so a few thousand postings take as long as downloading them.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from app.discovery import boards as feeds
from app.discovery import fit
from app.discovery.facts import RULES
from app.discovery.service import candidate_context
from app.llm.tasks import JobAnalysis
from app.matching.engine import match_job
from app.profile.store import preferences
from app.storage.repository import canonical_job_key, upsert_job

log = logging.getLogger(__name__)
SHOWN = 12
LEAST_SCORE = 55.0
PER_COMPANY = 3  # one big employer shouldn't fill the list
# An application in one of these states doesn't stop the user from trying that job again.
_OVER = ("cancelled", "failed", "withdrawn")
# Not finished. Looking for jobs is only possible when no form is waiting, so one of these was left behind.
UNFINISHED = ("preparing", "waiting_user", "ready_for_review", "stuck")


def wanted_cities(conn: psycopg.Connection) -> list[str]:
    cities = preferences(conn).get("preferred_locations") or []
    if not cities:
        row = conn.execute("SELECT value FROM candidate_facts WHERE key = 'current_city' AND superseded_at IS NULL "
                           "AND status IN ('verified', 'user_preference')").fetchone()
        cities = [row["value"]] if row else []
    return [str(c) for c in cities]


def _kept(conn: psycopg.Connection) -> dict[tuple[str, str], tuple[str, str, JobAnalysis | None]]:
    return {(r["source"], r["source_job_id"]): (r["updated"], r["body"], JobAnalysis(**r["facts"]) if r["facts"] and r["rules"] == RULES else None)
            for r in conn.execute("SELECT source, source_job_id, updated, body, facts, rules FROM postings").fetchall()}


def _keep(conn: psycopg.Connection, jobs: list[feeds.OpenJob]) -> None:
    """Only a job that is new or changed has to be read the next time."""
    with conn.cursor() as cur:
        cur.executemany("""INSERT INTO postings (source, source_job_id, updated, body, facts, rules) VALUES (%s, %s, %s, %s, %s, %s)
                           ON CONFLICT (source, source_job_id) DO UPDATE SET updated = EXCLUDED.updated, body = EXCLUDED.body, facts = EXCLUDED.facts,
                               rules = EXCLUDED.rules, seen_at = now()""",
                        [(j.source, j.id, j.updated, j.text.replace("\0", ""), Jsonb(j.facts.model_dump()) if j.facts else None, RULES) for j in jobs])
    conn.execute("DELETE FROM postings WHERE seen_at < now() - interval '30 days'")
    conn.commit()


def find_jobs(conn: psycopg.Connection, *, boards: list[feeds.Board] | None = None, http=None,
              say: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Blocking: run it in a thread. Returns what the panel shows."""
    started = time.time()
    ctx, cities = candidate_context(conn), wanted_cities(conn)
    boards = feeds.known_boards() if boards is None else boards
    found = feeds.search(boards, cities=cities, years=ctx["experience_years"], http=http, kept=_kept(conn), say=say)
    _keep(conn, found.texts)

    applied = {r["canonical_key"] for r in conn.execute(
        "SELECT j.canonical_key FROM applications a JOIN jobs j ON j.id = a.job_id WHERE NOT (a.status = ANY(%s))",
        ([*_OVER, *UNFINISHED],)).fetchall()}
    skipped = {r["canonical_key"] for r in conn.execute(
        "SELECT canonical_key FROM jobs WHERE skipped_at IS NOT NULL").fetchall()}
    scored, main = [], fit.main_language(ctx["items"])
    for job in found.jobs:
        m = match_job(job.facts, skills=ctx["skills"], experience_years=ctx["experience_years"],
                      preferences={**ctx["preferences"], "preferred_locations": cities}, items=ctx["items"])
        key = canonical_job_key(job.company, job.title, job.location)
        score = fit.adjust(m.score, job.facts, job.title, skills=ctx["skills"], main=main, years=ctx["experience_years"])
        # A posting that names none of the user's skills is another kind of work, whatever its title says.
        if m.hard_reject or score < LEAST_SCORE or not m.matched_required or key in applied or key in skipped:
            continue
        scored.append((score, job, m))
    scored.sort(key=lambda x: (-x[0], x[1].company, x[1].title))

    shown: list[dict[str, Any]] = []
    per: dict[str, int] = {}
    seen: set[str] = set()
    for score, job, m in scored:
        key = canonical_job_key(job.company, job.title, "")
        if per.get(job.company, 0) >= PER_COMPANY or key in seen:
            continue
        per[job.company] = per.get(job.company, 0) + 1
        seen.add(key)
        job_id = upsert_job(conn, source=job.source, source_job_id=job.id, url=job.url, company=job.company, title=job.title,
                            location=job.location, description=job.text[:20000])
        conn.execute("UPDATE jobs SET apply_url = %s, last_open_at = now() WHERE id = %s", (job.form_url, job_id))
        conn.execute("""INSERT INTO job_analysis (job_id, analysis, match, score, model) VALUES (%s, %s, %s, %s, 'rules')
                        ON CONFLICT (job_id) DO UPDATE SET analysis = EXCLUDED.analysis, match = EXCLUDED.match,
                            score = EXCLUDED.score, model = EXCLUDED.model, created_at = now()""",
                     (job_id, Jsonb(job.facts.model_dump()), Jsonb(m.as_dict()), m.score))
        conn.commit()
        low, high = job.facts.experience_min_years, job.facts.experience_max_years
        shown.append({"id": job_id, "title": job.title, "company": job.company, "location": job.location, "url": job.url,
                      "score": score, "have": m.matched_required[:6], "missing": m.missing_required[:6],
                      "years": f"{low:g} to {high:g} years" if low is not None and high is not None else
                               f"{low:g}+ years" if low is not None else ""})
        if len(shown) >= SHOWN:
            break
    return {"at": time.time(), "seconds": round(time.time() - started, 1), "jobs": shown, "fitting": len(scored),
            "looked_at": found.looked_at, "boards": found.boards, "failed": len(found.failed), "cities": cities,
            "tailor": ctx["preferences"].get("tailor_resume", True) is not False}
