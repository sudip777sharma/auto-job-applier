"""Job discovery: search a site (or read the page the user opened), store jobs,
open the top listings, analyse and match them.

Paced and capped on purpose: a person browsing doesn't open forty postings in
ten seconds, and job boards ban accounts that do.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from app.browser.gateway import BrowserGateway
from app.core.errors import AgentError, DomainNotApproved
from app.discovery.adapters import Blocker, GenericAdapter, JobListing, adapter_for
from app.discovery.facts import company_from, enough, job_facts
from app.llm.client import LlmClient
from app.llm.tasks import JobAnalysis, analyze_job, strip_company
from app.matching.engine import match_job
from app.profile.store import list_items, preferences, verified_skills
from app.storage.repository import upsert_job

log = logging.getLogger(__name__)


@dataclass
class Pacing:
    min_seconds: float = 3.0
    max_seconds: float = 7.0

    async def wait(self) -> None:
        if self.max_seconds > 0:
            await asyncio.sleep(random.uniform(self.min_seconds, self.max_seconds))


@dataclass
class DiscoveryReport:
    source: str
    listings: list[JobListing] = field(default_factory=list)
    job_ids: list[int] = field(default_factory=list)
    analyzed: list[dict[str, Any]] = field(default_factory=list)
    blocker: Blocker | None = None
    needs_domain: str | None = None
    errors: list[str] = field(default_factory=list)
    seconds: float = 0.0
    browser_calls: int = 0
    llm_calls: int = 0


def candidate_context(conn: psycopg.Connection) -> dict[str, Any]:
    exp = conn.execute(
        "SELECT value, status FROM candidate_facts WHERE key = 'total_experience_years' AND superseded_at IS NULL"
    ).fetchone()
    years = float(exp["value"]) if exp and exp["status"] == "verified" and isinstance(exp["value"], (int, float)) else None
    return {"skills": verified_skills(conn), "experience_years": years, "preferences": preferences(conn),
            "items": [i.model_dump(mode="json") for i in list_items(conn, usable_only=True)]}


def read_job(llm: LlmClient | None, description: str, *, title: str, company: str = "", location: str = "",
             page_title: str = "") -> tuple[JobAnalysis, str]:
    """(the job's facts, what read them). Rules read most pages in milliseconds; the model, which takes
    20 to 90 seconds on a laptop, only the ones where the rules don't find enough."""
    if company.lower() == "unknown":
        company = ""
    company = company or company_from(page_title, title)
    facts = job_facts(description, title=strip_company(title, company), company=company, location=location)
    if enough(facts) or llm is None:
        return facts, "rules"
    analysis = analyze_job(llm, description, page_title=" | ".join(dict.fromkeys(t for t in (page_title, title) if t)))
    analysis.company = analysis.company or facts.company
    analysis.title = strip_company(analysis.title, analysis.company) or facts.title
    analysis.location = analysis.location or facts.location
    if analysis.experience_min_years is None:
        analysis.experience_min_years, analysis.experience_max_years = facts.experience_min_years, facts.experience_max_years
    return analysis, getattr(llm, "model", "scripted")


def analyze_and_match(conn: psycopg.Connection, llm: LlmClient | None, job_id: int, description: str, title: str,
                      listing: JobListing | None, ctx: dict[str, Any], *, page_title: str = "") -> dict[str, Any]:
    """Blocking (model + database). Async callers run it in a thread: a CPU model call takes seconds,
    and a blocked event loop stops answering Playwright MCP's pings, which drops the browser session
    after about 5 s."""
    analysis, reader = read_job(llm, description, title=title or (listing.title if listing else ""),
                                company=listing.company if listing else "", location=listing.location if listing else "",
                                page_title=page_title)
    m = match_job(analysis, skills=ctx["skills"], experience_years=ctx["experience_years"],
                  preferences=ctx["preferences"], items=ctx["items"])
    conn.execute(
        """INSERT INTO job_analysis (job_id, analysis, match, score, model) VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (job_id) DO UPDATE SET analysis = EXCLUDED.analysis, match = EXCLUDED.match,
               score = EXCLUDED.score, model = EXCLUDED.model, created_at = now()""",
        (job_id, Jsonb(analysis.model_dump()), Jsonb(m.as_dict()), m.score, reader))
    conn.execute("UPDATE jobs SET description = %s WHERE id = %s", (description[:20000], job_id))
    conn.commit()
    return {"job_id": job_id, "title": analysis.title, "company": analysis.company, "score": m.score,
            "reasons": m.reasons, "missing_required": m.missing_required}


async def discover(gateway: BrowserGateway, conn: psycopg.Connection, llm: LlmClient | None, *,
                   query: str | None = None, location: str = "", url: str | None = None,
                   adapter: GenericAdapter | None = None, open_top: int = 5, pacing: Pacing | None = None,
                   one_job: bool = False) -> DiscoveryReport:
    """Search by query on a site adapter, by URL, or (both None) read the current page.

    ``one_job``: ``url`` is the one job the user chose. Only that page is read; other jobs that it
    links to are never opened or saved."""
    started, calls0 = time.perf_counter(), len(gateway.metrics)
    llm_calls0 = len(llm.calls) if llm else 0
    pacing = pacing or Pacing()
    target = url
    if adapter is None:
        adapter = adapter_for(url) if url else None
    if query and adapter is not None and not url:
        target = adapter.search_url(query, location)
    report = DiscoveryReport(source=adapter.source if adapter else "current_page")
    try:
        if target:
            await gateway.navigate(target)
        snap = await gateway.snapshot()
        adapter = adapter or adapter_for(snap.url or "")
        report.source = adapter.source
        if blocker := adapter.detect_blocker(snap):
            report.blocker = blocker
            return report
        if one_job and url and (why := adapter.not_that_job(url, snap)):
            report.blocker = Blocker("closed", why)
            return report
        report.listings = [] if one_job else adapter.extract_listings(snap)
        if not report.listings and (url or not query):
            # A single job page (a URL the user gave, or the page they opened).
            posting = adapter.extract_posting(snap)
            if posting.title and len(posting.description) > 40:
                listing = JobListing(adapter.source, adapter.job_id(snap.url or url or ""), snap.url or url or "",
                                     posting.title, posting.company, posting.location, posting.description[:400])
                job_id = upsert_job(conn, source=listing.source, source_job_id=listing.source_job_id, url=listing.url,
                                    company=listing.company or "unknown", title=listing.title,
                                    location=listing.location, description=posting.description[:20000])
                report.listings, report.job_ids = [listing], [job_id]
                if llm is not None:
                    try:
                        report.analyzed.append(await asyncio.to_thread(
                            analyze_and_match, conn, llm, job_id, posting.description, posting.title, listing,
                            candidate_context(conn), page_title=posting.page_title))
                    except AgentError as exc:
                        report.errors.append(f"{listing.title}: {exc}")
                return report
        for listing in report.listings:
            report.job_ids.append(upsert_job(conn, source=listing.source, source_job_id=listing.source_job_id,
                                             url=listing.url, company=listing.company or "unknown",
                                             title=listing.title, location=listing.location))
        ctx = candidate_context(conn)
        for listing, job_id in list(zip(report.listings, report.job_ids))[:open_top]:
            await pacing.wait()
            await gateway.navigate(listing.url)
            page = await gateway.snapshot()
            if blocker := adapter.detect_blocker(page):
                report.blocker = blocker
                break
            posting = adapter.extract_posting(page)
            if llm is None:
                conn.execute("UPDATE jobs SET description = %s WHERE id = %s", (posting.description[:20000], job_id))
                conn.commit()
                continue
            try:
                report.analyzed.append(await asyncio.to_thread(
                    analyze_and_match, conn, llm, job_id, posting.description, posting.title, listing, ctx,
                    page_title=posting.page_title))
            except AgentError as exc:
                report.errors.append(f"{listing.title}: {exc}")
    except DomainNotApproved as exc:
        report.needs_domain = exc.detail.get("host")
    finally:
        report.seconds = time.perf_counter() - started
        report.browser_calls = len(gateway.metrics) - calls0
        report.llm_calls = (len(llm.calls) - llm_calls0) if llm else 0
    report.analyzed.sort(key=lambda a: a["score"], reverse=True)
    return report
