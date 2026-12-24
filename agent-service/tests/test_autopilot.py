"""Section 2: the one-screen flow inside the app, through the API, with a fake browser,
a scripted model and a throwaway PostgreSQL schema. Not a real browser."""

from __future__ import annotations

import contextlib
import json
import time

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from app.api.main import create_app
from app.api.runtime import Runtime
from app.autopilot.memory import memory_for, typed_value
from app.config import Settings
from app.llm.client import ScriptedLlm
from app.profile.models import FactKey
from app.rag.embed import HashingEmbedder
from tests.conftest import PG_DSN
from tests.docs_fixtures import RESUME_LINES, write_pdf
from tests.fakes import El, FakeMcp, FakePage

PRACTICE = "http://127.0.0.1:8766/apply.html"
WHY = "Describe a REST API you built."  # answered from the resume's own lines (resume_answers.py)
CLAIM = "I built REST APIs in Spring Boot for an order management system."
NOTICE = "Notice period (in days)"
SALARY = "Expected CTC"


class PrefixMcp(FakeMcp):
    """Serves the practice page whatever ?run=... the flow adds."""

    async def call(self, name, arguments):
        if name == "browser_navigate":
            arguments = {**arguments, "url": arguments["url"].split("?", 1)[0]}
        return await super().call(name, arguments)


def practice_page(*, salary=False, url=PRACTICE) -> FakePage:
    def sent(p):
        p.texts.append("Thank you for applying")

    elements = [El("textbox", "Full Name", "e5", required=True), El("textbox", NOTICE, "e6", required=True),
                El("textbox", WHY, "e7", required=True)]
    if salary:
        elements.append(El("textbox", SALARY, "e8", required=True))
    elements.append(El("button", "Submit application", "e9", on_click=sent))
    return FakePage(url=url, title="Java Developer - Acme", heading="Java Developer",
                    texts=["Acme", "Pune", "Required: Java, Spring Boot. 2-4 years."], elements=elements)


def llm():
    return ScriptedLlm({
        "analyze_job": [json.dumps({"title": "Java Developer", "company": "Acme", "location": "Pune",
                                    "required_skills": ["Java", "Spring Boot"]})] * 4,
    })


@pytest.fixture
def env(pg, tmp_path):
    schema = pg.execute("SELECT current_schema() AS s").fetchone()["s"]
    dsn = f"{PG_DSN}?options=-csearch_path%3D{schema},public"
    settings = Settings(upload_root=tmp_path / "docs", screenshot_dir=tmp_path / "shots", state_dir=tmp_path / "state",
                        database_url=dsn, ui_dist=tmp_path / "no-ui")
    saver = InMemorySaver()  # stands in for the PostgreSQL checkpointer: it outlives one app instance

    @contextlib.contextmanager
    def app_instance(page: FakePage, *, blank: bool = False, second: bool | Exception = False):
        """``second``: a second browser for the next form, or what connecting to it raises."""
        mcp, other = (PrefixMcp(FakePage(url="about:blank" if blank else "http://127.0.0.1/", title="", elements=[]),
                                pages={PRACTICE: page}, harness=True) for _ in range(2))

        @contextlib.asynccontextmanager
        async def connect():
            yield mcp

        @contextlib.asynccontextmanager
        async def connect_second():
            if isinstance(second, Exception):
                raise second
            yield other

        async def make_runtime():
            return Runtime(settings, dsn=dsn, mcp_connect=connect, llm=model, embedder=HashingEmbedder(),
                           vision=None, checkpointer=saver, second_connect=connect_second if second else None)

        app = create_app(make_runtime, allowed_hosts=frozenset({"testserver"}))
        with TestClient(app, headers={"X-AJA-Token": app.state.api_token}) as c:
            c.mcp, c.second = mcp, other
            yield c

    model = llm()
    return app_instance, tmp_path, model, pg


def wait_phase(c, *phases, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        s = c.get("/api/auto/state").json()
        if s["phase"] in phases and not s["busy"]:
            return s
        time.sleep(0.05)
    s = c.get("/api/auto/state").json()
    raise AssertionError(f"still {s['phase']}: {s['message']}")


def setup_profile(c, env):
    _, tmp_path, model, pg = env
    c.put("/api/profile/facts/full_name", json={"value": "Demo Candidate"})
    pdf = write_pdf(tmp_path / "cv.pdf", RESUME_LINES)
    assert c.post("/api/documents", files={"file": ("cv.pdf", pdf.read_bytes(), "application/pdf")},
                  data={"kind": "resume", "title": "Backend resume"}).status_code == 200
    model.responses["pick_resume_lines"] = [json.dumps({"lines": [1]})] * 6  # the model only picks the line


def answer_ask(c, state, values: dict[str, str], keep: set[str] = frozenset()):
    refs = {q["label"]: q["ref"] for q in state["interrupt"]["questions"]}
    answers = {refs[label]: v for label, v in values.items()}
    return c.post("/api/auto/reply", json={"answers": answers, "remember": [refs[x] for x in keep]})


def test_one_action_runs_to_review_and_asks_only_for_what_is_missing(env, monkeypatch):
    make = env[0]
    page = practice_page()
    with make(page) as c:
        setup_profile(c, env)
        assert c.get("/api/auto/state").json()["phase"] == "idle"
        assert c.post("/api/auto/start", json={"url": ""}).status_code == 200
        s = wait_phase(c, "ask")
        labels = [q["label"] for q in s["interrupt"]["questions"]]
        assert labels == [NOTICE], "asked for something the resume or profile already answers"
        assert s["job"]["title"] == "Java Developer" and s["job"]["score"] is not None
        notice = s["interrupt"]["questions"][0]
        assert notice["memory"] == {"kind": "fact", "key": "notice_period_days", "default": True, "sensitive": False}
        assert answer_ask(c, s, {NOTICE: "30"}, keep={NOTICE}).status_code == 200
        s = wait_phase(c, "review")
        filled = {f["label"]: f for f in s["interrupt"]["filled"]}
        assert filled[WHY]["source"] == "generated:confirmed"   # typed in, marked as drafted on the review
        assert page.find("e7").value and page.find("e6").value == "30"
        assert s["saved"] == [NOTICE]
        assert c.get("/api/profile").json()["facts"][-1]["value"] in (30, [30], "30") or \
            any(f["key"] == "notice_period_days" and f["value"] == 30 for f in c.get("/api/profile").json()["facts"])
        assert "Thank you for applying" not in page.texts       # nothing sent before approval
        c.post("/api/auto/reply", json={"approve": True})
        s = wait_phase(c, "done")
        assert "Thank you for applying" in page.texts and s["message"].startswith("Submitted")


def test_a_drafted_answer_can_be_edited_on_the_review_screen(env):
    make = env[0]
    page = practice_page()
    with make(page) as c:
        setup_profile(c, env)
        c.put("/api/profile/facts/notice_period_days", json={"value": 30})
        c.post("/api/auto/start", json={"url": ""})
        s = wait_phase(c, "review")
        why = next(f for f in s["interrupt"]["filled"] if f["label"] == WHY)
        old_nonce = s["interrupt"]["nonce"]
        c.post("/api/auto/reply", json={"edits": {why["ref"]: "I like the payments work at Acme."}})
        s = wait_phase(c, "review")
        assert page.find("e7").value == "I like the payments work at Acme."
        assert s["interrupt"]["nonce"] != old_nonce                       # a new review, a new approval
        edited = next(f for f in s["interrupt"]["filled"] if f["label"] == WHY)
        assert edited["source"] == "user:this_application"
        assert "Thank you for applying" not in page.texts


def test_pay_is_remembered_unless_the_user_unticks_it(env):
    make = env[0]
    with make(practice_page(salary=True)) as c:
        setup_profile(c, env)
        c.post("/api/auto/start", json={"url": ""})
        s = wait_phase(c, "ask")
        salary = next(q for q in s["interrupt"]["questions"] if q["label"] == SALARY)
        assert salary["memory"]["sensitive"] and salary["memory"]["default"]
        answer_ask(c, s, {NOTICE: "about 2 or 3 weeks", SALARY: "12 LPA"}, keep={NOTICE})
        s = wait_phase(c, "review")
        keys = {f["key"] for f in c.get("/api/profile").json()["facts"]}
        assert "expected_ctc" not in keys                                   # unticked: not kept
        assert "notice_period_days" not in keys                             # not a single number: not kept
        assert any("needs a single number" in x for x in s["saved"])


def test_a_waiting_application_survives_a_restart(env):
    make = env[0]
    page = practice_page()
    with make(page) as c:
        setup_profile(c, env)
        c.put("/api/profile/facts/notice_period_days", json={"value": 30})
        c.post("/api/auto/start", json={"url": ""})
        before = wait_phase(c, "review")
    # The app restarts: new process, new browser on a blank page, same database and checkpoints.
    page.find("e5").value = page.find("e6").value = page.find("e7").value = ""
    with make(page, blank=True) as c:
        # The old review was for a page that no longer exists: the form is opened and filled again by itself.
        s = wait_phase(c, "review", "done")
        assert s["phase"] == "review" and s["restored"] and s["task_id"] == before["task_id"]
        assert s["interrupt"]["nonce"] != before["interrupt"]["nonce"] and "Thank you for applying" not in page.texts
        assert page.find("e5").value == "Demo Candidate" and page.find("e7").value
        c.post("/api/auto/reply", json={"approve": True})
        assert wait_phase(c, "done")["message"].startswith("Submitted")


def test_a_question_waiting_before_a_restart_can_still_be_answered(env):
    make = env[0]
    page = practice_page()
    with make(page) as c:
        setup_profile(c, env)
        c.post("/api/auto/start", json={"url": ""})
        wait_phase(c, "ask")
    with make(page, blank=True) as c:
        s = wait_phase(c, "ask")
        assert [q["label"] for q in s["interrupt"]["questions"]] == [NOTICE]
        answer_ask(c, s, {NOTICE: "30"})
        s = wait_phase(c, "review")
        assert page.find("e6").value == "30" and page.find("e7").value   # the draft too, typed after reopening


def test_real_sites_are_scored_but_not_filled_unless_turned_on(env):
    make = env[0]
    with make(practice_page()) as c:
        setup_profile(c, env)
        c.mcp.pages["https://careers.acme.example/jobs/1"] = practice_page(url="https://careers.acme.example/jobs/1")
        c.post("/api/domains", json={"host": "careers.acme.example", "status": "approved"})
        c.post("/api/auto/start", json={"url": "https://careers.acme.example/jobs/1"})
        s = wait_phase(c, "scored", "failed")
        assert s["phase"] == "scored" and s["task_id"] is None


def test_start_refuses_what_is_not_a_web_link_and_a_second_run(env):
    make = env[0]
    with make(practice_page()) as c:
        assert c.post("/api/auto/start", json={"url": "javascript:alert(1)"}).status_code == 422
        assert c.post("/api/auto/reply", json={"approve": True}).status_code == 409


@pytest.mark.parametrize("label, kind, default", [
    ("Why do you want to join us?", "answer", False),          # names one company: off by default
    ("Why would you be a good fit for this role?", "answer", False),
    ("How did you hear about us?", "answer", True),            # the same everywhere
    ("Describe a project you are proud of.", "answer", True),
    ("Expected CTC", "fact", True),                            # asked once is enough, for pay too
    ("Which is your current Location?", "fact", True),
    ("Would you be open to a night shift?", "answer", True),
    ("Notice period (in days)", "fact", True),
])
def test_where_an_answer_is_kept(label, kind, default):
    m = memory_for({"ref": "e1", "role": "textbox", "label": label, "outcome": "needs_user"})
    assert m is not None and (m.kind, m.default) == (kind, default)


def test_nothing_the_user_does_alone_is_kept():
    for outcome in ("user_only", "upload", "confirm_next", "confirm_generated"):
        assert memory_for({"ref": "e1", "role": "textbox", "label": "Full Name", "outcome": outcome}) is None
    assert memory_for({"ref": "e1", "role": "textbox", "label": "Password", "outcome": "needs_user"}) is None


def test_typed_values():
    assert typed_value(FactKey.NOTICE_PERIOD_DAYS, "30 days") == 30
    assert typed_value(FactKey.NOTICE_PERIOD_DAYS, "30 to 60") is None
    assert typed_value(FactKey.PREFERRED_LOCATIONS, "Pune, Bengaluru,") == ["Pune", "Bengaluru"]


def test_a_run_cut_off_while_working_is_reported_not_left_spinning(env):
    make, _, _, pg = env
    with make(practice_page()) as c:
        pass  # creates the tables
    pg.execute("INSERT INTO autopilot_runs (data) VALUES (%s)",
               (json.dumps({"phase": "working", "url": PRACTICE, "steps": [], "job": None, "interrupt": None,
                            "task_id": "gone", "message": "", "saved": [], "drafts": {}, "restored": False,
                            "started": 0}),))
    pg.commit()
    with make(practice_page()) as c:
        s = c.get("/api/auto/state").json()
        assert s["phase"] == "failed" and "stopped while it was working" in s["message"]
