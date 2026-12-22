"""FastAPI backend for the UI. Local only: binds to 127.0.0.1 by default.

Run with the launcher (``python -m app.launcher``) rather than directly.
"""

from __future__ import annotations

import hmac
import logging
import secrets
import shutil
from dataclasses import asdict
import tempfile
import uuid
from urllib.parse import urlsplit
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any, Awaitable, Callable

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from langgraph.types import Command
from pydantic import BaseModel, Field

from app.api.runtime import Runtime, TaskInfo
from app.browser.domains import SUGGESTED, list_domains, normalize_host, set_domain
from app.browser.policy import check_apply_allowed
from app.core.errors import AgentError, PolicyViolation
from app.discovery.adapters import IndeedAdapter, NaukriAdapter
from app.discovery.service import Pacing, discover
from app.llm.tasks import JobAnalysis
from app.matching.engine import select_resume
from app.profile import store as pstore
from app.profile.models import CandidateFact, FactKey, FactStatus
from app.rag.extract import ExtractionError
from app.rag.store import DOCUMENT_KINDS, ingest_document, retrieve
from app.skills.registry import list_skills, retire
from app.storage import repository as repo

log = logging.getLogger(__name__)


class FactIn(BaseModel):
    value: Any
    status: FactStatus = FactStatus.VERIFIED
    source: str = "user:ui"
    confidence: float | None = Field(default=None, ge=0, le=1)


class PreferenceIn(BaseModel):
    value: Any


class DiscoverIn(BaseModel):
    site: str = Field(pattern="^(naukri|indeed|url|current_page)$")
    query: str = ""
    location: str = ""
    url: str | None = None
    open_top: int = Field(default=5, ge=0, le=15)


class ApplyIn(BaseModel):
    job_id: int
    url: str | None = None  # the application form URL, if different from the job URL
    resume_document_id: int | None = None


class ResumeIn(BaseModel):
    payload: dict[str, Any]


class TrackerPatch(BaseModel):
    status: str | None = None
    notes: str | None = None
    follow_up_on: date | None = None


class DomainIn(BaseModel):
    host: str
    status: str = Field(pattern="^(approved|blocked)$")
    note: str = ""


class AnswerIn(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    answer: str = Field(min_length=1, max_length=4000)


LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]", "::1"})
TOKEN_COOKIE = "aja_token"
TOKEN_HEADER = "x-aja-token"


def _host_only(value: str) -> str:
    value = value.strip().lower()
    if value.startswith("["):  # [::1]:8000
        return value[: value.find("]") + 1]
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def create_app(make_runtime: Callable[[], Awaitable[Runtime]], *, api_token: str | None = None,
               allowed_hosts: frozenset[str] = LOOPBACK_HOSTS) -> FastAPI:
    """Build the API.

    Any web page open on the laptop can send requests to 127.0.0.1, and a page
    on a domain that re-resolves to 127.0.0.1 (DNS rebinding) can read the
    answers. So every request must name a loopback Host, any Origin must be
    loopback too, and every /api request must carry this launch's token: the
    launcher opens ``/?k=<token>`` once, which sets a SameSite=Strict cookie.
    """
    state: dict[str, Runtime] = {}
    token = api_token or secrets.token_urlsafe(32)
    hosts = frozenset(h.lower() for h in allowed_hosts)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state["rt"] = await make_runtime()
        yield
        await state["rt"].close()

    app = FastAPI(title="Auto Job Applier", lifespan=lifespan)
    app.state.api_token = token

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = _host_only(request.headers.get("host", ""))
        if host not in hosts:
            return JSONResponse({"detail": "unknown host"}, status_code=421)
        origin = request.headers.get("origin")
        if origin is not None and (urlsplit(origin).scheme != "http" or (urlsplit(origin).hostname or "") not in
                                   {h.strip("[]") for h in hosts}):
            return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        if request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"detail": "cross-site request refused"}, status_code=403)
        path = request.url.path
        if path == "/" and (k := request.query_params.get("k")):
            if not hmac.compare_digest(k, token):
                return JSONResponse({"detail": "wrong launch link; use the one the launcher printed"}, status_code=401)
            response = RedirectResponse("/", status_code=303)
            response.set_cookie(TOKEN_COOKIE, token, httponly=True, samesite="strict", path="/")
            return response
        if path.startswith("/api/"):
            supplied = request.headers.get(TOKEN_HEADER) or request.cookies.get(TOKEN_COOKIE) or ""
            if not hmac.compare_digest(supplied, token):
                return JSONResponse({"detail": "missing or wrong launch token; open the link the launcher printed"},
                                    status_code=401)
        return await call_next(request)

    def rt() -> Runtime:
        return state["rt"]

    def conn():
        return rt().pool.connection()

    # ------------------------------------------------------------------ health

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        from app.launcher import check_services  # shared with the launcher's preflight

        return await check_services(rt().settings, runtime=rt())

    # ------------------------------------------------------------------ profile

    @app.get("/api/profile")
    def get_profile() -> dict[str, Any]:
        with conn() as c:
            facts = c.execute("SELECT key, value, status, source, confidence, document_id, created_at "
                              "FROM candidate_facts WHERE superseded_at IS NULL ORDER BY key").fetchall()
            return {"facts": facts, "items": [i.model_dump(mode="json") for i in pstore.list_items(c)],
                    "preferences": pstore.preferences(c), "fact_keys": [k.value for k in FactKey],
                    "preference_keys": sorted(pstore.PREFERENCE_KEYS)}

    @app.put("/api/profile/facts/{key}")
    def put_fact(key: FactKey, body: FactIn) -> dict[str, str]:
        try:
            fact = CandidateFact(key=key, value=body.value, status=body.status, source=body.source)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        with conn() as c:
            repo.save_fact(c, fact)
            if body.confidence is not None:
                c.execute("UPDATE candidate_facts SET confidence = %s WHERE key = %s AND superseded_at IS NULL",
                          (body.confidence, key.value))
                c.commit()
        return {"saved": key.value}

    @app.post("/api/profile/items")
    def save_item(item: pstore.ProfileItem) -> dict[str, int]:
        with conn() as c:
            return {"id": pstore.save_item(c, item)}

    @app.delete("/api/profile/items/{item_id}")
    def delete_item(item_id: int) -> dict[str, int]:
        with conn() as c:
            pstore.delete_item(c, item_id)
        return {"deleted": item_id}

    @app.put("/api/preferences/{key}")
    def put_pref(key: str, body: PreferenceIn) -> dict[str, str]:
        with conn() as c:
            try:
                pstore.set_preference(c, key, body.value)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        return {"saved": key}

    @app.delete("/api/preferences/{key}")
    def forget_pref(key: str) -> dict[str, str]:
        with conn() as c:
            pstore.forget_preference(c, key)
        return {"forgotten": key}

    @app.get("/api/answers")
    def answers() -> list[dict]:
        with conn() as c:
            return c.execute("SELECT id, question, answer, evidence, approved_at, use_count FROM approved_answers "
                             "ORDER BY approved_at DESC").fetchall()

    @app.post("/api/answers")
    def approve(body: AnswerIn) -> dict[str, str]:
        with conn() as c:
            pstore.approve_answer(c, body.question, body.answer, [])
        return {"saved": body.question}

    # ------------------------------------------------------------------ documents

    @app.post("/api/documents")
    def upload_document(file: UploadFile = File(...), kind: str = Form(...), title: str = Form(...)) -> dict[str, Any]:
        if kind not in DOCUMENT_KINDS:
            raise HTTPException(422, f"kind must be one of {sorted(DOCUMENT_KINDS)}")
        suffix = Path(file.filename or "").suffix.lower()
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / f"upload{suffix}"
            with target.open("wb") as out:
                shutil.copyfileobj(file.file, out, length=1 << 16)
            try:
                with conn() as c:
                    r = ingest_document(c, target, kind=kind, title=title, store_root=rt().settings.upload_root,
                                        embedder=rt().embedder)
                    c.execute("UPDATE documents SET original_name = %s WHERE id = %s AND original_name LIKE 'upload%%'",
                              (Path(file.filename or "document").name[:200], r.document_id))
                    c.commit()
            except ExtractionError as exc:
                raise HTTPException(422, str(exc)) from exc
        return asdict(r)

    @app.get("/api/documents")
    def documents() -> list[dict]:
        with conn() as c:
            return c.execute("""SELECT d.id, d.kind, d.title, d.original_name, d.version, d.is_original, d.parent_id,
                                       d.archived, d.created_at, count(c.id) AS chunks,
                                       count(c.embedding) AS embedded
                                FROM documents d LEFT JOIN chunks c ON c.document_id = d.id
                                GROUP BY d.id ORDER BY d.kind, d.title, d.version DESC""").fetchall()

    @app.post("/api/documents/{doc_id}/archive")
    def archive(doc_id: int) -> dict[str, int]:
        with conn() as c:
            c.execute("UPDATE documents SET archived = TRUE WHERE id = %s", (doc_id,))
            c.commit()
        return {"archived": doc_id}

    @app.get("/api/search")
    def search(q: str, k: int = 6) -> dict[str, Any]:
        with conn() as c:
            hits, stats = retrieve(c, q, embedder=rt().embedder, k=min(k, 20))
        return {"mode": stats.mode, "seconds": round(stats.seconds, 4), "notes": stats.notes,
                "hits": [{**asdict(h), "citation": h.citation()} for h in hits]}

    # ------------------------------------------------------------------ domains, skills

    @app.get("/api/domains")
    def domains() -> dict[str, Any]:
        with conn() as c:
            return {"domains": list_domains(c), "suggested": list(SUGGESTED)}

    @app.post("/api/domains")
    def decide_domain(body: DomainIn) -> dict[str, str]:
        try:
            host = normalize_host(body.host)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        with conn() as c:
            set_domain(c, host, body.status, body.note)
        return {"host": host, "status": body.status}

    @app.get("/api/skills")
    def skills() -> list[dict]:
        with conn() as c:
            return list_skills(c)

    @app.get("/api/skills/{skill_id}")
    def skill(skill_id: int) -> dict:
        from app.skills.registry import get_skill

        with conn() as c:
            try:
                return get_skill(c, skill_id)
            except AgentError as exc:
                raise HTTPException(404, str(exc)) from exc

    @app.post("/api/skills/{skill_id}/retire")
    def retire_skill(skill_id: int) -> dict[str, int]:
        with conn() as c:
            retire(c, skill_id)
        return {"retired": skill_id}

    # ------------------------------------------------------------------ discovery & jobs

    @app.post("/api/discover")
    async def start_discovery(body: DiscoverIn) -> dict[str, str]:
        runtime = rt()

        async def work(info: TaskInfo) -> None:
            gw = await runtime.browser()
            adapter = {"naukri": NaukriAdapter(), "indeed": IndeedAdapter()}.get(body.site)
            with runtime.pool.connection() as c:
                report = await discover(gw, c, runtime.llm, query=body.query or None, location=body.location,
                                        url=body.url if body.site == "url" else None, adapter=adapter,
                                        open_top=body.open_top, pacing=Pacing())
            info.result = {"source": report.source, "listings": len(report.listings), "job_ids": report.job_ids,
                           "analyzed": report.analyzed, "errors": report.errors, "seconds": round(report.seconds, 1),
                           "browser_calls": report.browser_calls, "llm_calls": report.llm_calls,
                           "blocker": asdict(report.blocker) if report.blocker else None,
                           "needs_domain": report.needs_domain}
            info.status = ("needs_domain" if report.needs_domain else "blocked" if report.blocker else "done")

        return {"task_id": runtime.spawn("discovery", work).task_id}

    @app.get("/api/jobs")
    def jobs(min_score: float = 0) -> list[dict]:
        with conn() as c:
            return c.execute("""SELECT j.id, j.source, j.url, j.company, j.title, j.location, j.first_seen_at,
                                       a.score, a.match, a.analysis,
                                       (SELECT status FROM applications p WHERE p.job_id = j.id
                                        ORDER BY p.id DESC LIMIT 1) AS application_status
                                FROM jobs j LEFT JOIN job_analysis a ON a.job_id = j.id
                                WHERE coalesce(a.score, 0) >= %s
                                ORDER BY a.score DESC NULLS LAST, j.first_seen_at DESC""", (min_score,)).fetchall()

    @app.get("/api/jobs/{job_id}")
    def job(job_id: int) -> dict:
        with conn() as c:
            row = c.execute("SELECT j.*, a.analysis, a.match, a.score FROM jobs j LEFT JOIN job_analysis a "
                            "ON a.job_id = j.id WHERE j.id = %s", (job_id,)).fetchone()
        if not row:
            raise HTTPException(404, "no such job")
        return row

    # ------------------------------------------------------------------ applications

    @app.post("/api/applications")
    async def apply(body: ApplyIn) -> dict[str, Any]:
        runtime = rt()
        with runtime.pool.connection() as c:
            job_row = c.execute("SELECT j.*, a.analysis FROM jobs j LEFT JOIN job_analysis a ON a.job_id = j.id "
                                "WHERE j.id = %s", (body.job_id,)).fetchone()
            if not job_row:
                raise HTTPException(404, "no such job")
            analysis = JobAnalysis.model_validate(job_row["analysis"] or {"title": job_row["title"]})
            resumes = c.execute("""SELECT d.id, d.title, d.version, d.stored_path, d.original_name,
                                          string_agg(ch.text, ' ') AS text
                                   FROM documents d JOIN chunks ch ON ch.document_id = d.id
                                   WHERE d.kind = 'resume' AND NOT d.archived GROUP BY d.id""").fetchall()
            prefs = pstore.preferences(c)
            profile = repo.load_profile(c)
        by_id = {r["id"]: r for r in resumes}
        if body.resume_document_id is not None:
            if body.resume_document_id not in by_id:
                raise HTTPException(422, "that resume isn't an active resume document")
            chosen = by_id[body.resume_document_id]
            choice_reason = "chosen by you"
        else:
            choice = select_resume(analysis, resumes, preferred_title=prefs.get("resume_preference"))
            if choice.needs_user:
                raise HTTPException(409, {"reason": choice.reason, "scores": choice.scores})
            chosen, choice_reason = by_id[choice.document_id], choice.reason
        task_id = uuid.uuid4().hex
        try:
            check_apply_allowed(body.url or job_row["url"])
        except PolicyViolation as exc:
            raise HTTPException(422, str(exc)) from exc
        start = {"task_id": task_id, "url": body.url or job_row["url"], "job_id": body.job_id,
                 "company": analysis.company or job_row["company"], "title": analysis.title or job_row["title"],
                 "resume_document_id": chosen["id"], "resume_path": chosen["stored_path"],
                 "resume_label": f"{chosen['title']} v{chosen['version']}",
                 "resume_filename": chosen.get("original_name") or f"{chosen['title']}.pdf"}

        async def work(info: TaskInfo) -> None:
            await runtime.drive_application(info, start, profile)

        runtime.spawn("application", work, task_id)
        return {"task_id": task_id, "resume": start["resume_label"], "resume_reason": choice_reason}

    @app.post("/api/applications/{task_id}/resume")
    async def resume_application(task_id: str, body: ResumeIn) -> dict[str, str]:
        runtime = rt()
        info = runtime.tasks.get(task_id)
        if info is not None and info.status == "running":
            raise HTTPException(409, "the agent is still working on this application")
        if not body.payload:
            raise HTTPException(422, "payload must not be empty")
        with runtime.pool.connection() as c:
            profile = repo.load_profile(c)

        async def work(i: TaskInfo) -> None:
            await runtime.drive_application(i, Command(resume=body.payload), profile)

        runtime.spawn("application", work, task_id)
        return {"task_id": task_id}

    @app.get("/api/tasks/{task_id}")
    async def task(task_id: str) -> dict[str, Any]:
        runtime = rt()
        info = runtime.tasks.get(task_id)
        out: dict[str, Any] = info.__dict__.copy() if info else {"task_id": task_id, "status": "unknown"}
        if (info is None or info.kind == "application") and runtime.gateway is not None:
            with runtime.pool.connection() as c:
                saved = await runtime.application_state(task_id, repo.load_profile(c))
            if saved:
                out["checkpoint_status"] = saved["values"].get("status")
                if saved["interrupt"] and (info is None or info.status != "running"):
                    out["interrupt"], out["status"] = saved["interrupt"], "waiting_user"
        return out

    @app.get("/api/applications")
    def tracker() -> list[dict]:
        with conn() as c:
            return c.execute("""SELECT p.task_id, p.status, p.created_at, p.updated_at, p.submitted_at, p.follow_up_on,
                                       p.notes, p.match_score, j.company, j.title, j.location, j.url, j.source,
                                       d.title AS resume_title, d.version AS resume_version, a.score
                                FROM applications p JOIN jobs j ON j.id = p.job_id
                                LEFT JOIN documents d ON d.id = p.resume_document_id
                                LEFT JOIN job_analysis a ON a.job_id = j.id
                                ORDER BY p.updated_at DESC""").fetchall()

    @app.patch("/api/applications/{task_id}")
    def update_tracker(task_id: str, body: TrackerPatch) -> dict[str, str]:
        with conn() as c:
            if body.status is not None:
                if body.status not in repo.TRACKER_STATUSES:
                    raise HTTPException(422, f"status must be one of {sorted(repo.TRACKER_STATUSES)}")
                repo.set_status(c, task_id, body.status)
            if body.notes is not None or body.follow_up_on is not None:
                c.execute("UPDATE applications SET notes = coalesce(%s, notes), follow_up_on = coalesce(%s, follow_up_on), "
                          "updated_at = now() WHERE task_id = %s", (body.notes, body.follow_up_on, task_id))
                c.commit()
            repo.append_event(c, task_id, "user_update", body.model_dump(mode="json", exclude_none=True))
        return {"task_id": task_id}

    @app.get("/api/applications/{task_id}/events")
    def app_events(task_id: str) -> list[dict]:
        with conn() as c:
            return repo.events(c, task_id)

    @app.get("/api/applications/{task_id}/answers")
    def app_answers(task_id: str) -> list[dict]:
        with conn() as c:
            return c.execute("""SELECT x.field_label, x.answer, x.source, x.evidence FROM application_answers x
                                JOIN applications p ON p.id = x.application_id WHERE p.task_id = %s ORDER BY x.id""",
                             (task_id,)).fetchall()

    # ------------------------------------------------------------------ UI

    @app.get("/api/time")
    def server_time() -> dict[str, int]:
        import time as _t

        return {"ms": int(_t.time() * 1000)}

    dist = None
    try:
        from app.config import get_settings

        dist = get_settings().ui_dist
    except Exception:  # settings errors surface in /api/health
        pass
    if dist and (dist / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            if path.startswith("api/"):
                raise HTTPException(404, "no such API route")
            return FileResponse(dist / "index.html")

    return app
