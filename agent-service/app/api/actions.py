"""What the API endpoints and the one-screen flow both do: read a job, start and resume an application.

Kept out of the route functions so the one-screen flow (app/autopilot) calls the same code,
with the same rules, instead of calling the HTTP API from inside the process.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass
from typing import Any

from langgraph.types import Command

from app.api.runtime import Runtime, TaskInfo
from app.browser.policy import check_apply_allowed
from app.core.errors import PolicyViolation
from app.discovery.adapters import IndeedAdapter, NaukriAdapter
from app.discovery.service import Pacing, discover
from app.llm.tasks import JobAnalysis
from app.matching.engine import select_resume
from app.profile import store as pstore
from app.storage import repository as repo


class ActionError(Exception):
    """A request the user has to change; ``status`` is the HTTP status the API answers with."""

    def __init__(self, status: int, detail: Any) -> None:
        super().__init__(detail if isinstance(detail, str) else str(detail))
        self.status, self.detail = status, detail


@dataclass(frozen=True)
class Started:
    task_id: str
    resume: str
    resume_reason: str


def start_discovery(runtime: Runtime, *, site: str, url: str | None = None, query: str = "", location: str = "",
                    open_top: int = 5, one_job: bool = False) -> TaskInfo:
    async def work(info: TaskInfo) -> None:
        gw = await runtime.browser()
        adapter = {"naukri": NaukriAdapter(), "indeed": IndeedAdapter()}.get(site)
        with runtime.pool.connection() as c:
            report = await discover(gw, c, runtime.llm, query=query or None, location=location,
                                    url=url if site == "url" else None, adapter=adapter, open_top=open_top,
                                    pacing=Pacing(), one_job=one_job)
        info.result = {"source": report.source, "listings": len(report.listings), "job_ids": report.job_ids,
                       "analyzed": report.analyzed, "errors": report.errors, "seconds": round(report.seconds, 1),
                       "browser_calls": report.browser_calls, "llm_calls": report.llm_calls,
                       "blocker": asdict(report.blocker) if report.blocker else None,
                       "needs_domain": report.needs_domain}
        info.status = "needs_domain" if report.needs_domain else "blocked" if report.blocker else "done"

    return runtime.spawn("discovery", work)


def start_application(runtime: Runtime, job_id: int, *, url: str | None = None,
                      resume_document_id: int | None = None) -> Started:
    with runtime.pool.connection() as c:
        job_row = c.execute("SELECT j.*, a.analysis FROM jobs j LEFT JOIN job_analysis a ON a.job_id = j.id "
                            "WHERE j.id = %s", (job_id,)).fetchone()
        if not job_row:
            raise ActionError(404, "no such job")
        analysis = JobAnalysis.model_validate(job_row["analysis"] or {"title": job_row["title"]})
        resumes = c.execute("""SELECT d.id, d.title, d.version, d.stored_path, d.original_name,
                                      string_agg(ch.text, ' ') AS text
                               FROM documents d JOIN chunks ch ON ch.document_id = d.id
                               WHERE d.kind = 'resume' AND NOT d.archived GROUP BY d.id""").fetchall()
        prefs = pstore.preferences(c)
        profile = repo.load_profile(c)
    by_id = {r["id"]: r for r in resumes}
    if resume_document_id is not None:
        if resume_document_id not in by_id:
            raise ActionError(422, "that resume isn't an active resume document")
        chosen, reason = by_id[resume_document_id], "chosen by you"
    else:
        choice = select_resume(analysis, resumes, preferred_title=prefs.get("resume_preference"))
        if choice.needs_user:
            raise ActionError(409, {"reason": choice.reason, "scores": choice.scores})
        chosen, reason = by_id[choice.document_id], choice.reason
    target = url or job_row["url"]
    try:
        check_apply_allowed(target)
    except PolicyViolation as exc:
        raise ActionError(422, str(exc)) from exc
    task_id = uuid.uuid4().hex
    start = {"task_id": task_id, "url": target, "job_id": job_id,
             "company": analysis.company or job_row["company"], "title": analysis.title or job_row["title"],
             "resume_document_id": chosen["id"], "resume_path": chosen["stored_path"],
             "resume_label": f"{chosen['title']} v{chosen['version']}",
             "resume_filename": chosen.get("original_name") or f"{chosen['title']}.pdf"}

    async def work(info: TaskInfo) -> None:
        await runtime.drive_application(info, start, profile)

    runtime.spawn("application", work, task_id)
    return Started(task_id, start["resume_label"], reason)


def resume_application(runtime: Runtime, task_id: str, payload: dict[str, Any]) -> None:
    info = runtime.tasks.get(task_id)
    if info is not None and info.status == "running":
        raise ActionError(409, "the agent is still working on this application")
    if not payload:
        raise ActionError(422, "payload must not be empty")
    with runtime.pool.connection() as c:
        profile = repo.load_profile(c)

    async def work(i: TaskInfo) -> None:
        await runtime.drive_application(i, Command(resume=payload), profile)

    runtime.spawn("application", work, task_id)
