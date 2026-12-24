"""Finding jobs by itself, and filling the chosen ones one after another (app/discovery/finder.py, app/autopilot)."""

import json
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


def test_a_list_that_is_done_with_is_not_shown_again_at_the_next_start(env, feed):
    """24 December: after a restart the app said "None fits you right now", because all 12 jobs on the old list were done."""
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        c.mcp.pages.update({JOBS[0].url: form(JOBS[0])})
        c.post("/api/auto/find")
        s = wait_phase(c, "found")
        for j in s["found"]["jobs"]:
            if j["company"] != "Acme":
                c.post("/api/auto/skip", json={"job": j["id"]})
        c.post("/api/auto/fill", json={"jobs": [next(j["id"] for j in s["found"]["jobs"] if j["company"] == "Acme")]})
        assert wait_phase(c, "review", "failed", "done")["phase"] == "review"
        c.post("/api/auto/reply", json={"approve": False})
        assert wait_phase(c, "done", "failed")["found"]["jobs"] == []
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        s = c.get("/api/auto/state").json()
        assert s["phase"] == "idle" and "None fits" not in s["message"], "so the app looks again by itself"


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


def test_the_work_goes_on_by_itself_when_the_human_check_is_done(env, feed, monkeypatch):
    """The first real send: the site's picture check opened a moment after the click. The app had looked too early, called it
    unconfirmed and opened the next job, which threw the application away."""
    from app.autopilot import service

    monkeypatch.setattr(service, "CHECK_LOOK_SECONDS", 0.1)
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        page, looks = form(JOBS[0]), []
        page.elements[-1].on_click = lambda p: looks.append(0)
        real = c.mcp.call

        async def call(name, arguments):
            if name == "browser_snapshot" and looks:
                looks.append(1)
                if len(looks) == 5:
                    page.title = "Just a moment..."
            return await real(name, arguments)

        c.mcp.call = call
        c.mcp.pages.update({JOBS[0].url: page, JOBS[1].url: form(JOBS[1])})
        c.post("/api/auto/find")
        s = wait_phase(c, "found")
        ids = {j["company"]: j["id"] for j in s["found"]["jobs"]}
        c.post("/api/auto/fill", json={"jobs": [ids["Acme"], ids["Beta"]]})
        wait_phase(c, "review")
        c.post("/api/auto/reply", json={"approve": True})
        s = wait_phase(c, "ask", "review", "failed", "done")
        assert s["phase"] == "ask" and s["interrupt"]["questions"][0]["key"] == "human_check" and s["job"]["company"] == "Acme"
        page.title, page.elements, page.texts = "Acme", [], ["Application submitted!"]  # the user did the check
        end = time.time() + 15
        while time.time() < end and c.get("/api/auto/state").json()["job"]["company"] != "Beta":
            time.sleep(0.1)
        s = wait_phase(c, "review")
        assert s["job"]["company"] == "Beta" and s["results"][0]["sent"] is True, s["results"]
        assert _sends(c) == 1


def _send_first(c, page, *, others=()):
    """Fill Acme's form (and the others after it) up to the press that sends; ``page`` is what Acme's site shows."""
    c.mcp.pages.update({JOBS[0].url: page, **{j.url: form(j) for j in others}})
    c.post("/api/auto/find")
    s = wait_phase(c, "found")
    ids = {j["company"]: j["id"] for j in s["found"]["jobs"]}
    c.post("/api/auto/fill", json={"jobs": [ids["Acme"], *(ids[j.company] for j in others)]})
    assert wait_phase(c, "review", "failed", "done")["phase"] == "review"
    c.post("/api/auto/reply", json={"approve": True})
    return wait_phase(c, "ask", "review", "failed", "done")


def _until_job(c, company):
    end = time.time() + 20
    while time.time() < end and (c.get("/api/auto/state").json()["job"] or {}).get("company") != company:
        time.sleep(0.05)
    return wait_phase(c, "review", "ask", "failed", "done")


def test_a_code_the_site_mails_keeps_the_form_until_it_arrived(env, feed, monkeypatch):
    """The site asked for the code from the user's mail. The app waited 40 seconds and opened the next
    job while the user was typing it, so the application was lost."""
    from app.autopilot import service

    monkeypatch.setattr(service, "CHECK_LOOK_SECONDS", 0.1)
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        page = form(JOBS[0])

        def asks_for_a_code(p):
            p.texts = [*p.texts, "Security code", "A verification code was sent to test@example.com. Enter the 8-character code to confirm you're a human."]
            p.elements.insert(-1, El("textbox", "Security code", "e30"))

        page.elements[-1].on_click = asks_for_a_code
        s = _send_first(c, page, others=[JOBS[1]])
        [q] = s["interrupt"]["questions"]
        assert s["phase"] == "ask" and q["key"] == "site_code" and "mailed you a code" in q["reason"], (s["phase"], s["message"])
        assert s["steps"][-1]["text"] == "Waiting for the code from your mail" and "memory" in q and q["memory"] is None
        time.sleep(1.0)
        assert c.get("/api/auto/state").json()["job"]["company"] == "Acme", "it stays on this form for as long as the user needs"
        assert not [a for n, a in c.mcp.calls if n == "browser_fill_form" and "e30" in json.dumps(a)], "the app never types the code"
        page.texts, page.elements = ["Thank you for applying. Your application has been received."], []  # typed and sent by the user
        s = _until_job(c, "Beta")
        assert s["job"]["company"] == "Beta" and s["results"][0]["sent"] is True, s["results"]
        assert _sends(c) == 1, "the app pressed send once"


def test_the_app_sees_that_it_arrived_also_while_the_user_has_control(env, feed, monkeypatch):
    """He pressed Take control to type the code, as he was told to. He shouldn't have to give it back."""
    from app.autopilot import service

    monkeypatch.setattr(service, "CHECK_LOOK_SECONDS", 0.1)
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        page = form(JOBS[0])
        page.elements[-1].on_click = lambda p: p.texts.append("We sent a security code to your email. Enter the code to submit.")
        assert _send_first(c, page, others=[JOBS[1]])["interrupt"]["questions"][0]["key"] == "site_code"
        assert c.post("/api/auto/control", json={"action": "take"}).status_code == 200
        time.sleep(0.5)
        assert c.get("/api/auto/state").json()["control"] is True
        page.texts, page.elements = ["Thank you for applying."], []
        s = _until_job(c, "Beta")
        assert s["results"][0]["sent"] is True and not s["control"] and s["phase"] == "review", s["results"]


def test_skipping_while_the_site_waits_for_the_code_says_it_was_not_sent(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        page = form(JOBS[0])
        page.elements[-1].on_click = lambda p: p.texts.append("We sent a security code to your email. Enter the code to submit.")
        assert _send_first(c, page)["interrupt"]["questions"][0]["key"] == "site_code"
        c.post("/api/auto/skip", json={})
        s = wait_phase(c, "done", "failed")
        assert "wasn't sent" in s["message"] and s["results"][0]["sent"] is False
        assert _pick(c), "it is listed again, so it can be sent properly"


def _wants_a_code():
    page = form(JOBS[0])
    page.elements[-1].on_click = lambda p: p.texts.append("We sent a security code to your email. Enter the code to submit.")
    return page


def test_a_code_typed_after_the_skip_still_counts(env, feed, monkeypatch):
    """He skipped the last form, typed the code in the page all the same, and the company confirmed it.
    The app said "9 sent" and kept the application as withdrawn."""
    from app.autopilot import service

    monkeypatch.setattr(service, "CHECK_LOOK_SECONDS", 0.1)
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        page = _wants_a_code()
        assert _send_first(c, page)["interrupt"]["questions"][0]["key"] == "site_code"
        c.post("/api/auto/skip", json={})
        assert "wasn't sent" in wait_phase(c, "done", "failed")["message"]
        page.texts, page.elements = ["Thank you for applying. Your application has been received."], []
        end = time.time() + 10
        while time.time() < end and "wasn't sent" in (s := c.get("/api/auto/state").json())["message"]:
            time.sleep(0.05)
        assert s["results"][0]["sent"] is True and s["message"] == service.FINISHED["submitted"], (s["message"], s["results"])
        assert [r["status"] for r in env[3].execute("SELECT status FROM applications").fetchall()] == ["submitted"]
        c.post("/api/auto/find")
        assert "Acme" not in [j["company"] for j in wait_phase(c, "found", "failed", "done")["found"]["jobs"]], "it isn't offered again"


def test_after_a_skip_the_next_job_s_page_says_nothing_about_the_last_one(env, feed, monkeypatch):
    from app.autopilot import service

    monkeypatch.setattr(service, "CHECK_LOOK_SECONDS", 0.1)
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        assert _send_first(c, _wants_a_code(), others=[JOBS[1]])["interrupt"]["questions"][0]["key"] == "site_code"
        c.post("/api/auto/skip", json={})
        assert _until_job(c, "Beta")["results"][0]["sent"] is False
        c.post("/api/auto/reply", json={"approve": True})  # the second one is sent, and arrives
        c.mcp.page.texts, c.mcp.page.elements = ["Thank you for applying."], []
        s = wait_phase(c, "done", "failed", "ask")
        time.sleep(0.5)
        s = c.get("/api/auto/state").json()
        assert [r["sent"] for r in s["results"]][:1] == [False] and [r["status"] for r in env[3].execute("SELECT status FROM applications ORDER BY id").fetchall()][0] == "withdrawn"


@pytest.mark.parametrize("answer, sent, status", [("Yes", True, "submitted"), ("No", False, "failed")])
def test_when_the_site_says_nothing_the_user_is_asked_before_the_next_job(env, feed, monkeypatch, answer, sent, status):
    from app.workflow import application_graph

    monkeypatch.setattr(application_graph, "SEND_LOOKS", 3)
    monkeypatch.setattr(application_graph, "SEND_PAUSE", 0.01)
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        page = form(JOBS[0])
        page.elements[-1].on_click = lambda p: p.texts.append("Oops! Something went wrong on our side.")
        s = _send_first(c, page, others=[JOBS[1]])
        [q] = s["interrupt"]["questions"]
        assert s["phase"] == "ask" and q["key"] == "after_send" and "Something went wrong on our side" in q["reason"], s["message"]
        assert q["options"] == ["Yes", "No"] and q["memory"] is None
        c.post("/api/auto/reply", json={"answers": {q["ref"]: answer}})
        s = _until_job(c, "Beta")
        assert s["results"][0]["sent"] is sent, s["results"]
        assert env[3].execute("SELECT status FROM applications ORDER BY id LIMIT 1").fetchone()["status"] == status
        assert _sends(c) == 1


@pytest.mark.parametrize("said", ["There was an error verifying your application. Please try again.",
                                  "We couldn't submit your application. Your application submission was flagged as possible spam."])
def test_a_site_that_refuses_the_app_s_browser_is_said_as_that(env, feed, said):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        page = form(JOBS[0])
        page.elements[-1].on_click = lambda p: p.texts.append(said)
        s = _send_first(c, page, others=[JOBS[1]])
        s = _until_job(c, "Beta")
        assert s["results"][0]["sent"] is False and "doesn't take applications from the app's browser" in s["results"][0]["message"], s["results"]
        assert env[3].execute("SELECT status FROM applications ORDER BY id LIMIT 1").fetchone()["status"] == "failed"


def test_a_form_the_site_refuses_is_shown_again_with_the_reason(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        page = form(JOBS[0], extra=[El("textbox", "Portfolio code", "e4")])

        def refused(p):
            p.find("e4").invalid = True

        page.elements[-1].on_click = refused
        c.mcp.pages.update({JOBS[0].url: page})
        c.post("/api/auto/find")
        s = wait_phase(c, "found")
        c.post("/api/auto/fill", json={"jobs": [next(j["id"] for j in s["found"]["jobs"] if j["company"] == "Acme")]})
        first = wait_phase(c, "review")
        c.post("/api/auto/reply", json={"approve": True})
        time.sleep(0.3)
        s = wait_phase(c, "review", "ask", "failed", "done")
        assert s["phase"] in {"review", "ask"} and s["interrupt"].get("nonce") != first["interrupt"]["nonce"], s["message"]
        assert "Portfolio code" in json.dumps(s), "the reason is shown"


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


# ----------------------------------------------------------------- when the browser stops answering


def _pick(c, company="Acme"):
    c.post("/api/auto/find")
    s = wait_phase(c, "found")
    return next(j["id"] for j in s["found"]["jobs"] if j["company"] == company)


def test_a_file_window_the_user_left_open_is_closed_and_the_work_goes_on(env, feed):
    """The user pressed Attach in the agent's browser. The browser tool then refuses every call until that window is closed;
    the run stopped with "tool_call_failed: browser_console_messages failed"."""
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        c.mcp.pages.update({JOBS[0].url: form(JOBS[0])})
        open_windows, real = ["File chooser"], c.mcp.call

        async def call(name, arguments):
            if open_windows and name == "browser_file_upload" and not arguments:
                open_windows.pop()
                return "### Result\\nDone"
            if open_windows and name != "browser_navigate":
                return (f'### Error\\nError: Tool "{name}" does not handle the modal state.\\n### Modal state\\n'
                        f"- [{open_windows[-1]}]: can be handled by browser_file_upload")
            return await real(name, arguments)

        c.mcp.call = call
        c.post("/api/auto/fill", json={"jobs": [_pick(c)]})
        s = wait_phase(c, "review", "ask", "failed", "done")
        assert s["phase"] == "review", s["message"]
        assert not open_windows


def test_a_run_that_breaks_says_so_plainly_and_the_job_can_be_tried_again(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        c.mcp.pages.update({JOBS[0].url: form(JOBS[0])})
        real, broken = c.mcp.call, [True]

        async def call(name, arguments):
            if broken and name == "browser_fill_form":
                raise RuntimeError("browser_fill_form: Target page, context or browser has been closed")
            return await real(name, arguments)

        c.mcp.call = call
        job = _pick(c)
        c.post("/api/auto/fill", json={"jobs": [job]})
        s = wait_phase(c, "failed", "done", "review", "ask")
        assert s["phase"] == "failed" and "Nothing was sent" in s["message"] and "browser_" not in s["message"], s["message"]
        assert [r["status"] for r in env[3].execute("SELECT status FROM applications").fetchall()] == ["failed", "failed"], "tried twice by itself"
        broken.clear()
        assert _pick(c) == job, "it is listed again"
        c.post("/api/auto/fill", json={"jobs": [job]})
        assert wait_phase(c, "review", "ask", "failed", "done")["phase"] == "review"


def _breaks(c, when):
    """Every call that fills a form fails the way a broken connection does, as long as ``when()`` is true."""
    real, tried = c.mcp.call, []

    async def call(name, arguments):
        if name == "browser_fill_form" and when():
            tried.append(name)
            raise RuntimeError("browser_fill_form: Server-sent event exceeded the 1048576 byte limit")
        return await real(name, arguments)

    c.mcp.call = call
    return tried


def test_a_fault_of_the_app_is_tried_once_more_by_itself(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        c.mcp.pages.update({JOBS[0].url: form(JOBS[0])})
        tried = _breaks(c, lambda: len(tried) == 0)
        c.post("/api/auto/fill", json={"jobs": [_pick(c)]})
        s = wait_phase(c, "review", "ask", "failed", "done")
        assert s["phase"] == "review" and len(tried) == 1, (s["phase"], s["message"])
        assert "Trying this form once more" in " ".join(x["text"] for x in s["steps"]) and s["job"]["company"] == "Acme"
        assert [r["status"] for r in env[3].execute("SELECT status FROM applications ORDER BY id").fetchall()][0] == "failed"


def test_two_forms_stopped_by_the_app_end_the_round_and_the_rest_stays_listed(env, feed):
    """The night of 23 December: one fault stopped seven forms in a row, and the user was told they were done."""
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        c.mcp.pages.update({j.url: form(j) for j in JOBS})
        tried = _breaks(c, lambda: True)
        c.post("/api/auto/find")
        s = wait_phase(c, "found", "failed", "done")
        jobs = {j["company"]: j["id"] for j in s["found"]["jobs"]}
        c.post("/api/auto/fill", json={"jobs": [jobs["Acme"], jobs["Beta"], jobs["Gamma"]]})
        s = wait_phase(c, "failed", "done", "review", "ask")
        assert s["phase"] == "failed" and "not at the companies" in s["message"] and "other 1" in s["message"], s["message"]
        assert "browser_" not in s["message"] and "Nothing was sent" in s["message"]
        assert [(r["company"], r["sent"], r["fault"]) for r in s["results"]] == [("Acme", False, True), ("Beta", False, True)]
        assert len(tried) == 4, "two tries for each of the two forms, none for the third"
        assert {j["id"] for j in s["found"]["jobs"]} == set(jobs.values()), "a fault of the app takes no job off the list"
        c.post("/api/auto/find")
        again = wait_phase(c, "found", "failed", "done")
        assert set(jobs.values()) == {j["id"] for j in again["found"]["jobs"]}, "all three can be filled later"


def test_a_form_left_behind_does_not_hide_its_job(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        c.mcp.pages.update({JOBS[0].url: form(JOBS[0])})
        job = _pick(c)
        env[3].execute("INSERT INTO applications (task_id, job_id, status) VALUES ('old', %s, 'waiting_user')", (job,))
        env[3].commit()
        assert _pick(c) == job
        c.post("/api/auto/fill", json={"jobs": [job]})
        assert wait_phase(c, "review", "ask", "failed", "done")["phase"] == "review"
        assert env[3].execute("SELECT status FROM applications WHERE task_id = 'old'").fetchone()["status"] == "withdrawn"


def test_a_job_that_may_have_been_sent_is_never_filled_again(env, feed):
    from app.browser.gateway import SubmitLedger

    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        c.mcp.pages.update({JOBS[0].url: form(JOBS[0])})
        job = _pick(c)
        env[3].execute("INSERT INTO applications (task_id, job_id, status) VALUES ('old', %s, 'ready_for_review')", (job,))
        env[3].commit()
        SubmitLedger(c.app.state.autopilot.rt.settings.state_dir / "submits").begin("old", "n", {})
        c.post("/api/auto/fill", json={"jobs": [job]})
        s = wait_phase(c, "failed", "done", "review", "ask")
        assert s["phase"] in {"failed", "done"}, s["message"]
        assert env[3].execute("SELECT status FROM applications WHERE task_id = 'old'").fetchone()["status"] == "submitted_unconfirmed"
        assert _sends(c) == 0 and not [n for n, _ in c.mcp.calls if n == "browser_fill_form"]


def test_the_second_look_reads_only_what_is_new(pg):
    from app.profile.models import CandidateFact, FactKey, FactStatus
    from app.profile.store import set_preference
    from app.storage.repository import save_fact
    from tests.test_facts import BOARDS, Companies

    set_preference(pg, "preferred_locations", ["Bangalore", "Pune"])
    for key, value in ((FactKey.SKILLS, ["Java", "Spring Boot"]), (FactKey.TOTAL_EXPERIENCE_YEARS, 2.3)):
        save_fact(pg, CandidateFact(key=key, value=value, status=FactStatus.VERIFIED, source="user:synthetic"))
    pg.commit()
    web = Companies()
    first = finder.find_jobs(pg, boards=BOARDS, http=web.http)
    assert {j["company"] for j in first["jobs"]} == {"Acme", "Beta"} and "/v1/boards/acme/jobs/7" in web.asked
    web.asked.clear()
    again = finder.find_jobs(pg, boards=BOARDS, http=web.http)
    assert [j["id"] for j in again["jobs"]] == [j["id"] for j in first["jobs"]] and "/v1/boards/acme/jobs/7" not in web.asked
    kept = finder._kept(pg)[("greenhouse:acme", "7")]
    assert kept[2].required_skills == ["Java"] and kept[2].experience_min_years == 2, "what the rules read is kept too"
    pg.execute("UPDATE postings SET rules = 'older'")
    assert finder._kept(pg)[("greenhouse:acme", "7")][2] is None and len(finder.find_jobs(pg, boards=BOARDS, http=web.http)["jobs"]) == 2, "until the rules change"
    pg.execute("UPDATE postings SET seen_at = now() - interval '40 days'")
    finder.find_jobs(pg, boards=BOARDS[2:], http=web.http)
    assert pg.execute("SELECT count(*) AS n FROM postings").fetchone()["n"] == 0, "what is no longer listed is forgotten"


def test_more_companies_are_offered_and_the_next_look_reads_them(env, feed, monkeypatch):
    import asyncio

    from app.api import main

    looked = []

    class FakeScout:
        def __init__(self, folder, *, cities, years, wait):
            looked.append((cities, years, wait()))

        async def run(self):
            monkeypatch.setattr(feeds, "known_boards", lambda: [Board("greenhouse", str(n)) for n in range(40)])
            return 37

    monkeypatch.setattr(main, "Scout", FakeScout)
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        c.post("/api/auto/find")
        s = wait_phase(c, "found")
        assert s["more"] == 0
        pilot = c.app.state.autopilot
        asyncio.run(main.look_for_companies(pilot.rt, pilot, after=0))
        assert looked == [(["Pune"], 2.3, False)] and c.get("/api/auto/state").json()["more"] == 37
        monkeypatch.setattr(feeds, "search", lambda boards, **k: Search(jobs=list(JOBS), looked_at=5000, boards=len(boards)))
        c.post("/api/auto/find")
        s = wait_phase(c, "found")
        assert s["more"] == 0 and "5,000 open jobs at 40 companies" in s["message"]


def test_no_internet_is_not_the_same_as_no_jobs(env, feed, monkeypatch):
    from app.autopilot import service

    monkeypatch.setattr(service, "NO_LINE_PAUSES", (0.01, 0.01))
    looks = []

    def offline(boards, **k):
        looks.append(1)
        return Search(boards=3, failed=["One", "Two", "Three"]) if len(looks) != 5 else Search(jobs=list(JOBS), looked_at=900, boards=3)

    monkeypatch.setattr(feeds, "search", offline)
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        c.post("/api/auto/find")
        s = wait_phase(c, "found", "failed", "done")
        assert s["phase"] == "failed" and "internet" in s["message"] and "None fits" not in s["message"] and len(looks) == 3
        c.post("/api/auto/find")  # the line comes back while it waits
        assert wait_phase(c, "found", "failed", "done")["phase"] == "found" and len(looks) == 5
