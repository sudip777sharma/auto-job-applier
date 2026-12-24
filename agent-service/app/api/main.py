"""FastAPI backend for the UI. Local only: binds to 127.0.0.1 by default.

Run with the launcher (``python -m app.launcher``) rather than directly.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
import secrets
import shutil
from dataclasses import asdict
import tempfile
import webbrowser
from urllib.parse import quote, urlsplit
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.api import actions
from app.api.runtime import Runtime
from app.autopilot.memory import NUMBER_KEYS, typed_value
from app.autopilot.service import Autopilot, FlowError
from app.browser.domains import SUGGESTED, list_domains, normalize_host, set_domain
from app.core.errors import AgentError
from app.discovery.finder import wanted_cities
from app.discovery.scout import Scout
from app.discovery.service import candidate_context
from app.profile import public_pages, store as pstore
from app.profile.known import everything
from app.profile.models import CandidateFact, FactKey, FactStatus, shape_problem
from app.rag.extract import ExtractionError
from app.rag.store import DOCUMENT_KINDS, embed_missing, ingest_document, retrieve
from app.skills.registry import list_skills, retire
from app.storage import repository as repo

log = logging.getLogger(__name__)
RELEASE = Path(__file__).resolve().parents[3] / "release.json"  # written by scripts/release.sh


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


class AutoStartIn(BaseModel):
    url: str = Field(default="", max_length=2000)  # empty: the practice job


class AutoFillIn(BaseModel):
    jobs: list[int] = Field(min_length=1, max_length=20)


class AutoSkipIn(BaseModel):
    job: int | None = None  # a found job not to show again; empty: leave the form that is waiting


class AutoReplyIn(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict)
    remember: list[str] = Field(default_factory=list)  # refs whose answers the user ticked to keep
    declared: dict[str, str] = Field(default_factory=dict)  # the user's own consents and personal answers, never kept
    approve: bool | None = None
    edits: dict[str, str] = Field(default_factory=dict)  # review screen: changed answers, typed in and reviewed again
    confirm_skill: bool | None = None  # Keep (true) or Forget (false) the steps learned while the user had control


class AutoOwnIn(BaseModel):
    action: Literal["open", "sent", "here"]  # open the form in the user's Chrome again; the user says that it went through; send it from the agent's browser


class ChangedIn(BaseModel):
    l: str = Field(min_length=1, max_length=400)  # noqa: E741  (the box's label)
    v: str = Field(min_length=1, max_length=2000)


class ChromeIn(BaseModel):
    """What the extension in the user's Chrome says about the page it is on."""

    url: str = Field(default="", max_length=3000)
    text: str = Field(default="", max_length=60000)
    version: str = Field(default="", max_length=20)
    filled: int | None = None
    missing: list[str] = Field(default_factory=list, max_length=100)
    pressed: bool = False
    changed: list[ChangedIn] = Field(default_factory=list, max_length=40)  # what the user corrected or filled in there


class AutoControlIn(BaseModel):
    action: Literal["take", "resume"]


# The app's own pages that may be opened with the launch link.
OWN_PAGE = re.compile(r"/|/\?page=memory|/api/jobs/\d{1,12}/resume|/api/applications/[0-9a-f]{32}/resume")


class OpenIn(BaseModel):
    to: str = Field(max_length=120)


class TrackerPatch(BaseModel):
    status: str | None = None
    notes: str | None = None
    follow_up_on: date | None = None


class DomainIn(BaseModel):
    host: str
    status: str = Field(pattern="^(approved|blocked)$")
    note: str = ""


class ValueIn(BaseModel):
    value: str = Field(min_length=1, max_length=4000)


class AnswerIn(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    answer: str = Field(min_length=1, max_length=4000)


LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]", "::1"})
TOKEN_COOKIE = "aja_token"
TOKEN_HEADER = "x-aja-token"
CHROME_HEADER = "x-aja-chrome"  # the key of the extension in the user's own Chrome (app/browser/own_chrome.py)


def _host_only(value: str) -> str:
    value = value.strip().lower()
    if value.startswith("["):  # [::1]:8000
        return value[: value.find("]") + 1]
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def index_documents(runtime: Runtime) -> int:
    """Give documents saved before the embedding model was installed their vectors."""
    if runtime.embedder is None:
        return 0
    try:
        with runtime.pool.connection() as c:
            n = embed_missing(c, runtime.embedder)
        if n:
            log.info("indexed %d document chunks for meaning search", n)
        return n
    except Exception:  # search still works by keywords; the next start tries again
        log.exception("indexing documents failed")
        return 0


def read_public_pages(runtime: Runtime, *, now: bool = False) -> dict[str, Any]:
    """The user's own GitHub and portfolio site, once a week, or when they ask for it."""
    state = public_pages.State(runtime.settings.state_dir)
    with runtime.pool.connection() as c:
        if not now and (not runtime.settings.read_public_pages or not public_pages.is_due(c, state)):
            return state.read()
        return public_pages.read_and_keep(c, state, store_root=runtime.settings.upload_root, embedder=runtime.embedder)


def catch_up(runtime: Runtime) -> None:
    """What can wait until the app is open: vectors for older documents, and the user's public pages."""
    index_documents(runtime)
    try:
        read_public_pages(runtime)
    except Exception:  # the app works without them; the next start tries again
        log.exception("reading the user's public pages failed")


async def look_for_companies(runtime: Runtime, pilot: Autopilot, *, after: float = 90.0) -> None:
    """More companies with jobs in the user's cities, whenever no form is being filled. The first look for jobs goes first."""
    def about_the_user() -> tuple[list[str], float | None]:
        with runtime.pool.connection() as c:
            return wanted_cities(c), candidate_context(c)["experience_years"]

    try:
        await asyncio.sleep(after)
        cities, years = await asyncio.to_thread(about_the_user)
        if await Scout(runtime.settings.state_dir, cities=cities, years=years, wait=lambda: pilot.at_work).run():
            pilot.more_companies()
    except Exception:  # the app works with the companies it has; the next start goes on
        log.exception("looking for more companies failed")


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
        pilot = Autopilot(state["rt"])
        app.state.autopilot = pilot
        try:
            await pilot.recover()  # a run that was waiting for the user before a restart
        except Exception:  # the home page shows the old state; Details still works
            log.exception("could not restore the last run")
        pilot.look_at_start()
        # In a thread, so a big backlog doesn't hold up the home page.
        indexing = asyncio.get_running_loop().run_in_executor(None, catch_up, state["rt"])
        scouting = asyncio.get_running_loop().create_task(look_for_companies(state["rt"], pilot)) if state["rt"].settings.find_companies else None
        yield
        if scouting is not None:
            scouting.cancel()
        await asyncio.wait([indexing], timeout=10)
        await state["rt"].close()

    app = FastAPI(title="Auto Job Applier", lifespan=lifespan)
    app.state.api_token = token
    app.state.open_in_browser = webbrowser.open

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = _host_only(request.headers.get("host", ""))
        if host not in hosts:
            return JSONResponse({"detail": "unknown host"}, status_code=421)
        origin = request.headers.get("origin")
        if request.url.path.startswith("/api/chrome/"):
            # The extension in the user's Chrome. It has its own key, which opens nothing but these few addresses.
            own = state["rt"].own.key if "rt" in state else ""
            if not own or not hmac.compare_digest(request.headers.get(CHROME_HEADER) or "", own) or (origin is not None and not origin.startswith("chrome-extension://")):
                return JSONResponse({"detail": "not the app's own extension"}, status_code=401)
            return await call_next(request)
        if origin is not None and (urlsplit(origin).scheme != "http" or (urlsplit(origin).hostname or "") not in
                                   {h.strip("[]") for h in hosts}):
            return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        if request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"detail": "cross-site request refused"}, status_code=403)
        path = request.url.path
        if path == "/" and (k := request.query_params.get("k")):
            if not hmac.compare_digest(k, token):
                return JSONResponse({"detail": "wrong launch link; use the one the launcher printed"}, status_code=401)
            to = request.query_params.get("to") or "/"
            response = RedirectResponse(to if OWN_PAGE.fullmatch(to) else "/", status_code=303)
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

    @app.get("/api/about")
    def about() -> dict[str, Any]:
        """This version's own note: when it was checked, and what is new in it."""
        try:
            note = json.loads(RELEASE.read_text(encoding="utf-8"))
            return {"at": str(note["at"]), "new": [str(x) for x in note["new"]]}
        except (OSError, ValueError, KeyError, TypeError):
            return {"at": "", "new": []}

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

    # ------------------------------------------------------------------ memory: everything remembered, to see, change or forget

    @app.get("/api/memory")
    def memory() -> dict[str, Any]:
        last = public_pages.State(rt().settings.state_dir).read()
        with conn() as c:
            return {**everything(c), "github": {k: last.get(k) for k in ("user", "read_at", "problem")}}

    @app.post("/api/memory/github")
    def read_github_now() -> dict[str, Any]:
        """Read the user's GitHub and portfolio site again."""
        with conn() as c:
            if not c.execute("SELECT 1 FROM candidate_facts WHERE key IN ('github_url', 'portfolio_url') AND superseded_at IS NULL").fetchone():
                raise HTTPException(422, "Add your GitHub or portfolio link first")
        last = read_public_pages(rt(), now=True)
        return {k: last.get(k) for k in ("user", "read_at", "problem")}

    @app.delete("/api/memory/projects/{item_id}")
    def forget_project(item_id: int) -> dict[str, bool]:
        with conn() as c:
            return {"forgotten": public_pages.forget_project(c, public_pages.State(rt().settings.state_dir), item_id)}

    @app.put("/api/memory/facts/{key}")
    def change_fact(key: FactKey, body: ValueIn) -> dict[str, str]:
        value = typed_value(key, body.value)
        try:
            if value is None:
                raise ValueError("this one needs a single number" if key in NUMBER_KEYS else "it can't be empty")
            fact = CandidateFact(key=key, value=value, status=FactStatus.VERIFIED, source="user:memory page")
        except ValueError as exc:
            raise HTTPException(422, shape_problem(key, value) or str(exc)) from exc
        with conn() as c:
            repo.save_fact(c, fact)
        return {"saved": key.value}

    @app.delete("/api/memory/facts/{key}")
    def forget_fact(key: FactKey) -> dict[str, bool]:
        with conn() as c:
            return {"forgotten": pstore.forget_fact(c, key.value)}

    @app.put("/api/memory/answers/{answer_id}")
    def change_answer(answer_id: int, body: ValueIn) -> dict[str, bool]:
        with conn() as c:
            if not pstore.change_answer(c, answer_id, body.value.strip()):
                raise HTTPException(404, "that answer is gone")
        return {"saved": True}

    @app.delete("/api/memory/answers/{answer_id}")
    def forget_answer(answer_id: int) -> dict[str, bool]:
        with conn() as c:
            return {"forgotten": pstore.forget_answer(c, answer_id)}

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
        try:
            info = actions.start_discovery(rt(), site=body.site, url=body.url, query=body.query, location=body.location,
                                           open_top=body.open_top)
        except actions.ActionError as exc:
            raise HTTPException(exc.status, exc.detail) from exc
        return {"task_id": info.task_id}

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
        try:
            started = actions.start_application(rt(), body.job_id, url=body.url,
                                                resume_document_id=body.resume_document_id)
        except actions.ActionError as exc:
            raise HTTPException(exc.status, exc.detail) from exc
        return {"task_id": started.task_id, "resume": started.resume, "resume_reason": started.resume_reason}

    @app.post("/api/applications/{task_id}/resume")
    async def resume_application(task_id: str, body: ResumeIn) -> dict[str, str]:
        try:
            actions.resume_application(rt(), task_id, body.payload)
        except actions.ActionError as exc:
            raise HTTPException(exc.status, exc.detail) from exc
        return {"task_id": task_id}

    @app.get("/api/tasks/{task_id}")
    async def task(task_id: str) -> dict[str, Any]:
        runtime = rt()
        info = runtime.tasks.get(task_id)
        out: dict[str, Any] = {k: v for k, v in info.__dict__.items() if k != "desk"} if info else {"task_id": task_id, "status": "unknown"}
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

    @app.get("/api/jobs/{job_id}/resume")
    def job_resume(job_id: int) -> FileResponse:
        """The resume this job would get, to read before it is used."""
        try:
            path, name = actions.resume_for(rt(), job_id)
        except actions.ActionError as exc:
            raise HTTPException(exc.status, exc.detail) from exc
        return FileResponse(path, filename=name, content_disposition_type="inline")

    @app.get("/api/applications/{task_id}/resume")
    def sent_resume(task_id: str) -> FileResponse:
        """Exactly the file that was attached to this application's form."""
        folder = rt().settings.upload_root / "outgoing" / task_id
        files = sorted(folder.glob("*")) if re.fullmatch(r"[0-9a-f]{32}", task_id) and folder.is_dir() else []
        if not files:
            raise HTTPException(404, "no resume was attached there")
        return FileResponse(files[0], filename=files[0].name, content_disposition_type="inline")

    @app.post("/api/open")
    def open_page(body: OpenIn) -> dict[str, bool]:
        """Open one of the app's own pages in the user's browser. The island is a window of its own: a link in it would
        reach a browser that wasn't let in since the last restart."""
        if not OWN_PAGE.fullmatch(body.to):
            raise HTTPException(422, "not one of the app's pages")
        s = rt().settings
        return {"opened": bool(app.state.open_in_browser(f"http://{s.api_host}:{s.api_port}/?k={token}&to={quote(body.to, safe='/')}"))}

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

    # ------------------------------------------------------------------ one-screen flow

    def pilot() -> Autopilot:
        return app.state.autopilot

    @app.get("/api/auto/state")
    def auto_state(island: bool = False) -> dict[str, Any]:
        return pilot().view(from_island=island)

    @app.post("/api/auto/start")
    async def auto_start(body: AutoStartIn) -> dict[str, bool]:
        try:
            pilot().start(body.url.strip())
        except FlowError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return {"started": True}

    @app.post("/api/auto/find")
    async def auto_find() -> dict[str, bool]:
        try:
            pilot().find()
        except FlowError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return {"started": True}

    @app.post("/api/auto/fill")
    async def auto_fill(body: AutoFillIn) -> dict[str, bool]:
        try:
            pilot().fill(body.jobs)
        except FlowError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return {"started": True}

    @app.post("/api/auto/skip")
    async def auto_skip(body: AutoSkipIn) -> dict[str, bool]:
        try:
            pilot().skip_found(body.job) if body.job is not None else pilot().skip()
        except FlowError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return {"accepted": True}

    @app.post("/api/auto/reply")
    async def auto_reply(body: AutoReplyIn) -> dict[str, bool]:
        try:
            pilot().reply(answers=body.answers, remember_refs=body.remember, approve=body.approve, edits=body.edits,
                          confirm_skill=body.confirm_skill, declared=body.declared)
        except FlowError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return {"accepted": True}

    @app.post("/api/auto/control")
    async def auto_control(body: AutoControlIn) -> dict[str, bool]:
        try:
            if body.action == "take":
                await pilot().take_control()
            else:
                pilot().resume_control()
        except FlowError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return {"accepted": True}

    @app.post("/api/auto/own")
    async def auto_own(body: AutoOwnIn) -> dict[str, bool]:
        try:
            pilot().own_chrome(body.action)
        except FlowError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return {"accepted": True}

    # ------------------------------------------------------------------ the extension in the user's own Chrome

    @app.post("/api/chrome/hello")
    async def chrome_hello(body: ChromeIn) -> dict[str, bool]:
        return {"reload": pilot().chrome_hello(body.version)}

    @app.post("/api/chrome/form")
    async def chrome_form(body: ChromeIn) -> dict[str, Any]:
        return pilot().chrome_form(body.url, body.text, body.version)

    @app.post("/api/chrome/said")
    async def chrome_said(body: ChromeIn) -> dict[str, Any]:
        return pilot().chrome_said(body.url, body.text, filled=body.filled, missing=body.missing, pressed=body.pressed,
                                   changed=[(c.l, c.v) for c in body.changed])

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
