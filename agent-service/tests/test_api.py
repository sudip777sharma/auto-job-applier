"""API tests through FastAPI's TestClient, with a fake browser, a scripted
model and a throwaway PostgreSQL schema."""

import contextlib
import json
import time

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from app.api.main import create_app
from app.api.runtime import Runtime
from app.config import Settings
from app.llm.client import ScriptedLlm
from app.rag.embed import HashingEmbedder
from tests.conftest import PG_DSN
from tests.docs_fixtures import RESUME_LINES, write_pdf
from tests.fakes import El, FakeMcp, FakePage
from tests import test_discovery as listing
from tests.test_discovery import job_page

BOARD = "https://www.jobs-board.example"  # a made-up site with the listing pages of test_discovery
SEARCH, JOB1, JOB2 = (u.replace("https://www.naukri.com", BOARD) for u in (listing.SEARCH, listing.JOB1, listing.JOB2))


def search_page():
    page = listing.search_page()
    page.url = SEARCH
    for el in page.all():
        el.url = el.url and el.url.replace("https://www.naukri.com", BOARD)
    return page


@pytest.fixture
def client(pg, tmp_path):
    schema = pg.execute("SELECT current_schema() AS s").fetchone()["s"]
    dsn = f"{PG_DSN}?options=-csearch_path%3D{schema},public"
    pages = {SEARCH: search_page(),
             JOB1: job_page(JOB1, "Java Developer", ["Acme", "Pune", "Required: Java, Spring Boot. 2-4 years."]),
             JOB2: job_page(JOB2, "React Developer", ["Beta", "Pune", "Required: React. 1-3 years."])}
    form = FakePage(url=JOB1, title="Apply", heading="Apply", elements=[
        El("textbox", "Full Name", "e5", required=True), El("button", "Submit Application", "e9")])
    mcp = FakeMcp(FakePage(url="http://127.0.0.1/", title="", elements=[]), pages=pages)
    llm = ScriptedLlm({"analyze_job": [
        json.dumps({"title": "Java Developer", "company": "Acme", "location": "Pune",
                    "required_skills": ["Java", "Spring Boot"], "experience_min_years": 2, "experience_max_years": 4}),
        json.dumps({"title": "React Developer", "company": "Beta", "location": "Pune", "required_skills": ["React"]}),
    ]})
    settings = Settings(upload_root=tmp_path / "docs", screenshot_dir=tmp_path / "shots", database_url=dsn,
                        ui_dist=tmp_path / "no-ui")

    @contextlib.asynccontextmanager
    async def fake_connect():
        yield mcp

    async def make_runtime():
        return Runtime(settings, dsn=dsn, mcp_connect=fake_connect, llm=llm, embedder=HashingEmbedder(),
                       vision=None, checkpointer=InMemorySaver())

    # TestClient sends Host: testserver; the app only accepts hosts it is told to.
    app = create_app(make_runtime, allowed_hosts=frozenset({"testserver", "127.0.0.1", "localhost"}))
    with TestClient(app, headers={"X-AJA-Token": app.state.api_token}) as c:
        c.mcp, c.form, c.tmp = mcp, form, tmp_path
        yield c


def wait(c, task_id, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        t = c.get(f"/api/tasks/{task_id}").json()
        if t["status"] != "running":
            return t
        time.sleep(0.05)
    raise AssertionError("task did not finish")


def test_profile_preferences_and_documents(client, tmp_path):
    assert client.put("/api/profile/facts/full_name", json={"value": "Demo Candidate"}).status_code == 200
    assert client.put("/api/profile/facts/skills", json={"value": ["Java", "Spring Boot"]}).status_code == 200
    assert client.put("/api/profile/facts/email", json={"value": "  "}).status_code == 422
    assert client.put("/api/preferences/preferred_locations", json={"value": ["Pune"]}).status_code == 200
    assert client.put("/api/preferences/not_a_pref", json={"value": 1}).status_code == 422
    item = {"kind": "project", "title": "Ledger", "skills": ["Kafka"], "status": "verified", "source": "user:ui"}
    assert client.post("/api/profile/items", json=item).status_code == 200
    prof = client.get("/api/profile").json()
    assert {f["key"] for f in prof["facts"]} == {"full_name", "skills"}
    assert prof["preferences"] == {"preferred_locations": ["Pune"]} and prof["items"][0]["title"] == "Ledger"
    assert client.delete("/api/preferences/preferred_locations").status_code == 200
    assert client.get("/api/profile").json()["preferences"] == {}

    pdf = write_pdf(tmp_path / "cv.pdf", RESUME_LINES)
    r = client.post("/api/documents", files={"file": ("My CV.pdf", pdf.read_bytes(), "application/pdf")},
                    data={"kind": "resume", "title": "Backend resume"})
    assert r.status_code == 200 and r.json()["chunks"] > 0
    docs = client.get("/api/documents").json()
    assert docs[0]["original_name"] == "My CV.pdf" and docs[0]["embedded"] == docs[0]["chunks"]
    hits = client.get("/api/search", params={"q": "Kafka"}).json()
    assert hits["hits"] and "Backend resume v1" in hits["hits"][0]["citation"]
    bad = client.post("/api/documents", files={"file": ("x.exe", b"MZ", "application/octet-stream")},
                      data={"kind": "resume", "title": "x"})
    assert bad.status_code == 422


def test_discovery_needs_domain_then_runs(client):
    client.put("/api/profile/facts/skills", json={"value": ["Java", "Spring Boot"]})
    t = client.post("/api/discover", json={"site": "url", "url": SEARCH, "open_top": 2}).json()
    done = wait(client, t["task_id"])
    assert done["status"] == "needs_domain" and done["result"]["needs_domain"] == "www.jobs-board.example"
    assert client.post("/api/domains", json={"host": "www.jobs-board.example", "status": "approved"}).json()["host"] == "jobs-board.example"
    import app.discovery.service as svc
    svc.Pacing.__init__.__defaults__ = (0.0, 0.0)  # no waiting in tests
    t = client.post("/api/discover", json={"site": "url", "url": SEARCH, "open_top": 2}).json()
    done = wait(client, t["task_id"])
    assert done["status"] == "done", done
    jobs = client.get("/api/jobs").json()
    assert jobs[0]["title"] == "Java Developer" and jobs[0]["score"] > jobs[1]["score"]
    assert "Has 2 of 2 required skills" in jobs[0]["match"]["reasons"][0]


def test_sites_that_forbid_programs_are_refused(client):
    """Naukri's and Indeed's terms. The user's own account there is at stake."""
    for body in ({"site": "naukri", "query": "Java"}, {"site": "indeed", "query": "Java"}, {"site": "url", "url": listing.JOB1},
                 {"site": "url", "url": "https://in.indeed.com/viewjob?jk=1"}):
        r = client.post("/api/discover", json=body)
        assert r.status_code == 422 and "terms" in r.json()["detail"], body
    assert not [n for n, _ in client.mcp.calls if n == "browser_navigate"]


def test_apply_requires_resume_then_runs_to_review_and_tracks(client, tmp_path):
    client.post("/api/domains", json={"host": "jobs-board.example", "status": "approved"})
    client.put("/api/profile/facts/full_name", json={"value": "Demo Candidate"})
    job = client.post("/api/discover", json={"site": "url", "url": JOB1, "open_top": 0}).json()
    wait(client, job["task_id"])
    jobs = client.get("/api/jobs").json()
    # No resume yet: the API refuses to guess.
    assert client.post("/api/applications", json={"job_id": jobs[0]["id"]}).status_code == 409
    pdf = write_pdf(tmp_path / "cv.pdf", RESUME_LINES)
    client.post("/api/documents", files={"file": ("cv.pdf", pdf.read_bytes(), "application/pdf")},
                data={"kind": "resume", "title": "Backend resume"})
    client.mcp.pages[jobs[0]["url"]] = client.form
    r = client.post("/api/applications", json={"job_id": jobs[0]["id"]})
    assert r.status_code == 200, r.text
    t = wait(client, r.json()["task_id"])
    assert t["status"] == "waiting_user" and t["interrupt"]["kind"] == "approve_submit"
    assert client.form.find("e5").value == "Demo Candidate"
    assert client.post(f"/api/applications/{t['task_id']}/resume", json={"payload": {}}).status_code == 422
    # Cancel instead of approving: nothing is submitted, tracker says cancelled.
    client.post(f"/api/applications/{t['task_id']}/resume", json={"payload": {"approve": False}})
    t2 = wait(client, t["task_id"])
    assert t2["status"] == "cancelled"
    row = client.get("/api/applications").json()[0]
    assert row["status"] == "cancelled" and row["resume_title"] == "Backend resume"
    assert client.patch(f"/api/applications/{t['task_id']}", json={"status": "interview", "notes": "call Fri"}).status_code == 200
    assert client.patch(f"/api/applications/{t['task_id']}", json={"status": "hired!"}).status_code == 422
    assert client.get("/api/applications").json()[0]["status"] == "interview"
    kinds = [e["kind"] for e in client.get(f"/api/applications/{t['task_id']}/events").json()]
    assert kinds[0] == "opened" and "user_update" in kinds


def test_api_refuses_requests_without_the_launch_token(client):
    assert client.get("/api/profile", headers={"X-AJA-Token": "wrong"}).status_code == 401
    bare = TestClient(client.app)  # no token header, no cookie
    assert bare.get("/api/profile").status_code == 401


def test_launch_link_sets_the_token_cookie(client):
    token = client.app.state.api_token
    fresh = TestClient(client.app)
    r = fresh.get(f"/?k={token}", follow_redirects=False)
    assert r.status_code == 303 and "samesite=strict" in r.headers["set-cookie"].lower()
    assert fresh.get("/api/profile").status_code == 200  # the cookie is now sent
    assert TestClient(client.app).get("/?k=nope", follow_redirects=False).status_code == 401


def test_api_refuses_a_cross_site_fetch(client):
    assert client.get("/api/profile", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get("/api/profile", headers={"Origin": "http://127.0.0.1:5173"}).status_code == 200


def test_what_is_new_in_this_version(client, monkeypatch, tmp_path):
    from app.api import main

    monkeypatch.setattr(main, "RELEASE", tmp_path / "release.json")
    assert client.get("/api/about").json() == {"at": "", "new": []}, "a working copy that was never marked says nothing"
    (tmp_path / "release.json").write_text('{"at": "24 December 2026", "checked": "all tests", "new": ["Two windows"]}', encoding="utf-8")
    assert client.get("/api/about").json() == {"at": "24 December 2026", "new": ["Two windows"]}
