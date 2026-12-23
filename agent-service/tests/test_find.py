"""Finding jobs by itself, and filling the chosen ones one after another (app/discovery/finder.py, app/autopilot)."""

import time

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.discovery import boards as feeds
from app.discovery import finder
from app.discovery.boards import Board, OpenJob, Search
from app.discovery.facts import job_facts
from tests.fakes import El, FakeMcp, FakePage
from tests.test_autopilot import env, setup_profile, wait_phase  # noqa: F401  (env is a fixture)
from tests.test_workflow_product import *  # noqa: F401,F403  (fixtures)

HOST = "https://job-boards.greenhouse.io"
TEXT = "Requirements\nJava\nSpring Boot\n2-4 years of experience"


def posting(n, title, company, text=TEXT, location="Pune, India"):
    return OpenJob("greenhouse", company.lower(), str(n), f"{HOST}/{company.lower()}/jobs/{n}", title, company, location, text,
                   facts=job_facts(text, title=title, company=company, location=location))


JOBS = [posting(1, "Backend Engineer", "Acme"), posting(2, "Java Developer", "Beta"), posting(3, "Software Engineer", "Gamma"),
        posting(4, "Software Engineer", "Rusty", "Requirements\nRust\nElixir\nC++\n2-4 years of experience")]


def form(job, extra=()):
    return FakePage(url=job.url, title=f"Job Application for {job.title} at {job.company}", heading=job.title,
                    texts=["Pune", "Requirements: Java, Spring Boot."],
                    elements=[El("textbox", "Full Name", "e2", required=True), *extra, El("button", "Submit application", "e9")])


@pytest.fixture
def feed(monkeypatch):
    monkeypatch.setattr(feeds, "known_boards", lambda: [Board("greenhouse", t) for t in ("acme", "beta", "gamma")])
    monkeypatch.setattr(feeds, "search", lambda boards, **k: Search(jobs=list(JOBS), looked_at=900, boards=3, failed=["One"]))


def ready(c, env):
    setup_profile(c, env)
    from app.profile.models import CandidateFact, FactKey, FactStatus
    from app.profile.store import set_preference
    from app.storage.repository import save_fact
    set_preference(env[3], "preferred_locations", ["Pune"])
    for key, value in ((FactKey.SKILLS, ["Java", "Spring Boot"]), (FactKey.TOTAL_EXPERIENCE_YEARS, 2.3)):
        save_fact(env[3], CandidateFact(key=key, value=value, status=FactStatus.VERIFIED, source="user:synthetic"))
    env[3].commit()


def test_find_shows_what_fits_and_opens_nothing(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        assert c.post("/api/auto/find").status_code == 200
        s = wait_phase(c, "found", "failed", "done")
        assert s["phase"] == "found", s["message"]
        shown = [(j["company"], j["title"]) for j in s["found"]["jobs"]]
        assert set(shown) == {("Acme", "Backend Engineer"), ("Beta", "Java Developer"), ("Gamma", "Software Engineer")}
        assert "3 jobs fit you, out of 900 open jobs at 2 companies" in s["message"]
        assert s["found"]["jobs"][0]["have"] == ["Java", "Spring Boot"] and s["found"]["jobs"][0]["years"] == "2 to 4 years"
        assert not [n for n, _ in c.mcp.calls if n == "browser_navigate"], "looking for jobs opens no page"
        # "Not this one" is remembered: the next look leaves it out.
        gone = s["found"]["jobs"][0]["id"]
        assert c.post("/api/auto/skip", json={"job": gone}).status_code == 200
        c.post("/api/auto/find")
        s = wait_phase(c, "found", "failed", "done")
        assert len(s["found"]["jobs"]) == 2 and gone not in [j["id"] for j in s["found"]["jobs"]]


def test_the_chosen_jobs_are_filled_one_after_another_and_each_waits(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        board = FakePage(url=f"{HOST}/beta?error=true", title="Jobs at Beta", heading="Current openings",
                         texts=["The job you are looking for is no longer open."], elements=[])
        c.mcp.pages.update({JOBS[0].url: form(JOBS[0]), JOBS[1].url: board, JOBS[2].url: form(JOBS[2])})
        c.post("/api/auto/find")
        s = wait_phase(c, "found", "failed", "done")
        ids = {j["company"]: j["id"] for j in s["found"]["jobs"]}
        assert c.post("/api/auto/fill", json={"jobs": [ids["Acme"], ids["Beta"], ids["Gamma"]]}).status_code == 200
        s = wait_phase(c, "review", "ask", "failed", "done")
        assert s["phase"] == "review" and s["job"]["company"] == "Acme" and s["filling"]["n"] == 1 and s["filling"]["of"] == 3
        assert c.post("/api/auto/find").status_code == 409, "a form is waiting"
        assert not [a for n, a in c.mcp.calls if n == "browser_click" and a.get("target") == "e9"], "nothing was sent"
        c.post("/api/auto/reply", json={"approve": False})
        # The second job is closed: it is noted, and the third one is next.
        end = time.time() + 20
        while time.time() < end:
            s = c.get("/api/auto/state").json()
            if s["phase"] == "review" and s["job"]["company"] == "Gamma":
                break
            time.sleep(0.05)
        assert s["phase"] == "review" and s["job"]["company"] == "Gamma", (s["phase"], s["message"])
        assert [(r["company"], r["sent"]) for r in s["results"]] == [("Acme", False), ("Beta", False)]
        assert "closed" in s["results"][1]["message"]
        assert c.post("/api/auto/skip", json={}).status_code == 200
        s = wait_phase(c, "done", "failed")
        assert "All 3 are done: 0 sent, 3 not sent" in s["message"], s["message"]


def test_fill_needs_a_listed_job(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        assert c.post("/api/auto/fill", json={"jobs": [99]}).status_code == 422
        assert c.post("/api/auto/skip", json={}).status_code == 409


def test_where_the_form_is():
    assert JOBS[0].form_url == JOBS[0].url
    own = OpenJob("greenhouse", "acme", "77", "https://www.acme.com/careers?gh_jid=77", "x", "Acme", "", "")
    assert own.form_url == "https://boards.greenhouse.io/embed/job_app?for=acme&token=77"
    lever = OpenJob("lever", "b", "i", "https://jobs.lever.co/b/i", "x", "B", "", "")
    assert lever.form_url.endswith("/i/apply")


def test_the_list_is_kept_for_the_next_start(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        c.post("/api/auto/find")
        wait_phase(c, "found")
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        assert c.get("/api/auto/state").json()["phase"] == "found"


# ----------------------------------------------------------------- a human check is the user's


def check_page(url):
    return FakePage(url=url, title="Just a moment...", heading="Verify you are human", elements=[])


def _sends(c):
    return sum(1 for n, a in c.mcp.calls if n == "browser_click" and a.get("target") == "e9")


def test_a_human_check_before_the_form_is_left_to_the_user(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        c.mcp.pages.update({JOBS[0].url: check_page(JOBS[0].url)})
        c.post("/api/auto/find")
        s = wait_phase(c, "found")
        c.post("/api/auto/fill", json={"jobs": [next(j["id"] for j in s["found"]["jobs"] if j["company"] == "Acme")]})
        s = wait_phase(c, "ask", "failed", "done", "review")
        assert s["phase"] == "ask", s["message"]
        [q] = s["interrupt"]["questions"]
        assert q["key"] == "human_check" and "yourself" in q["reason"]
        assert not [n for n, _ in c.mcp.calls if n in {"browser_click", "browser_fill_form"}], "the check wasn't touched"
        c.mcp.page = form(JOBS[0])  # the user did it in the agent's browser
        c.mcp.pages.clear()
        assert c.post("/api/auto/reply", json={"answers": {}}).status_code == 200
        s = wait_phase(c, "review", "failed", "done")
        assert s["phase"] == "review", s["message"]


def test_a_human_check_after_sending_never_presses_send_again(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        page = form(JOBS[0])

        def pressed(p):
            p.title, p.elements = "Just a moment...", []

        page.elements[-1].on_click = pressed
        c.mcp.pages.update({JOBS[0].url: page})
        c.post("/api/auto/find")
        s = wait_phase(c, "found")
        c.post("/api/auto/fill", json={"jobs": [next(j["id"] for j in s["found"]["jobs"] if j["company"] == "Acme")]})
        s = wait_phase(c, "review", "ask", "failed", "done")
        assert s["phase"] == "review" and _sends(c) == 0
        c.post("/api/auto/reply", json={"approve": True})
        s = wait_phase(c, "ask", "failed", "done")
        assert s["phase"] == "ask", s["message"]
        assert "won't be sent again" in s["interrupt"]["questions"][0]["reason"]
        page.title, page.texts = "Thank you", ["Thank you for applying. Your application has been received."]
        c.post("/api/auto/reply", json={"answers": {}})
        s = wait_phase(c, "done", "failed", "review")
        assert s["phase"] == "done" and s["results"][0]["sent"] is True, (s["phase"], s["message"])
        assert _sends(c) == 1


def test_a_longer_list_of_companies_means_a_new_look(env, feed, monkeypatch):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        c.post("/api/auto/find")
        wait_phase(c, "found")
    monkeypatch.setattr(feeds, "known_boards", lambda: [Board("greenhouse", str(n)) for n in range(9)])
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        assert c.get("/api/auto/state").json()["phase"] == "idle"
