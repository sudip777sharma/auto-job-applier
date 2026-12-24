"""The next chosen form is filled in the agent's second browser while the user looks at the current one (app/autopilot/service.py).
Two stand-ins for the browsers, so what happens where is counted call by call."""

import time

import pytest

from app.autopilot import service
from tests.fakes import El, FakePage
from tests.test_autopilot import env, wait_phase  # noqa: F401  (env is a fixture)
from tests.test_find import JOBS, feed, form, ready  # noqa: F401  (feed is a fixture)
from tests.test_workflow_product import *  # noqa: F401,F403  (fixtures)

NOTICE = "What is your notice period, in words?"
BLANK = FakePage(url="http://127.0.0.1/", title="", elements=[])


def thanks(page):
    page.texts, page.elements = ["Thank you for applying."], []


def asking(job, *, sends=True):
    """A form with one question that only the user can answer."""
    page = form(job, extra=(El("textbox", NOTICE, "e3", required=True),))
    page.elements[-1].on_click = thanks if sends else None
    return page


def simple(job):
    page = form(job)
    page.elements[-1].on_click = thanks
    return page


def begin(c, env, pages, jobs):
    ready(c, env)
    for browser in (c.mcp, c.second):  # each browser has its own copy of every site
        browser.pages.update({job.url: make(job) for job, make in zip(jobs, pages)})
    c.post("/api/auto/find")
    ids = {j["company"]: j["id"] for j in wait_phase(c, "found")["found"]["jobs"]}
    assert c.post("/api/auto/fill", json={"jobs": [ids[j.company] for j in jobs]}).status_code == 200


def until(c, what, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        if what(s := c.get("/api/auto/state").json()):
            return s
        time.sleep(0.03)
    raise AssertionError((s["phase"], s["message"], s.get("next"), s["job"], [x["text"] for x in s["steps"]]))


def at(company, *phases):
    return lambda s: (s["job"] or {}).get("company") == company and s["phase"] in (phases or ("review",)) and not s["busy"]


def next_ready(company):
    return lambda s: (s["next"] or {}).get("company") == company and s["next"]["ready"]


def opened(browser):
    return [a["url"].rsplit("/", 3)[1] for n, a in browser.calls if n == "browser_navigate"]


def sends(browser):
    return len([1 for n, a in browser.calls if n == "browser_click" and a.get("target") == "e9"])


def test_the_next_form_is_ready_when_its_turn_comes(env, feed, caplog):
    caplog.set_level("INFO", logger="app.autopilot.service")
    with env[0](BLANK, second=True) as c:
        begin(c, env, [simple] * 3, JOBS[:3])
        until(c, at("Acme"))
        s = until(c, next_ready("Beta"))
        assert s["job"]["company"] == "Acme" and s["phase"] == "review" and not s["busy"], "the user still sees the first one"
        assert opened(c.mcp) == ["acme"] and opened(c.second) == ["beta"] and sends(c.second) == 0
        assert s["doing"] is None and not [a for a in s["activity"] if a["started"] > s["steps"][-1]["started"] + 0.2], "the island says nothing about the other form"
        waited = time.time()
        c.post("/api/auto/reply", json={"approve": True})
        s = until(c, at("Beta"))
        assert time.time() - waited < 3 and opened(c.second) == ["beta"], "shown as it stands, not opened again"
        assert s["results"][0]["sent"] is True and s["filling"]["n"] == 2 and s["interrupt"]["kind"] == "approve_submit"
        until(c, next_ready("Gamma"))
        assert opened(c.mcp) == ["acme", "gamma"], "the first browser takes the third form"
        c.post("/api/auto/reply", json={"approve": True})
        until(c, at("Gamma"))
        assert c.get("/api/auto/state").json()["next"] is None
        c.post("/api/auto/reply", json={"approve": True})
        s = until(c, lambda s: s["phase"] == "done" and not s["busy"])
        assert "All 3 are done: 3 sent, 0 not sent" in s["message"] and (sends(c.mcp), sends(c.second)) == (2, 1), "each was sent once, by its own press"
        ready = [r.getMessage() for r in caplog.records if "ready after" in r.getMessage()]
        assert [next(name for name in ("Acme", "Beta", "Gamma") if name in line) for line in ready][:2] == ["Acme", "Beta"] and all("snapshot" in line for line in ready[:2]), ready


def test_what_the_user_says_for_one_form_is_in_the_next_before_they_see_it(env, feed):
    with env[0](BLANK, second=True) as c:
        begin(c, env, [asking] * 2, JOBS[:2])
        s = until(c, at("Acme", "ask"))
        assert [q["label"] for q in s["interrupt"]["questions"]] == [NOTICE]
        until(c, next_ready("Beta"))
        c.post("/api/auto/reply", json={"answers": {s["interrupt"]["questions"][0]["ref"]: "Two months"}, "remember": [s["interrupt"]["questions"][0]["ref"]]})
        until(c, at("Acme"))
        until(c, next_ready("Beta"))
        assert c.second.page.find("e3").value == "60 days"  # kept as a number of days, and written the usual way
        # A correction on the review reaches it too.
        review = c.get("/api/auto/state").json()["interrupt"]
        ref = next(f["ref"] for f in review["filled"] if f["label"] == NOTICE)
        c.post("/api/auto/reply", json={"edits": {ref: "90 days"}})
        until(c, at("Acme"))
        until(c, lambda s: c.second.page.find("e3").value == "90 days" and next_ready("Beta")(s))
        c.post("/api/auto/reply", json={"approve": True})
        s = until(c, at("Beta", "review", "ask"))
        assert s["phase"] == "review" and next(f["value"] for f in s["interrupt"]["filled"] if f["label"] == NOTICE) == "90 days"
        c.post("/api/auto/reply", json={"approve": True})
        s = until(c, lambda s: s["phase"] == "done" and not s["busy"])
        assert "2 sent" in s["message"] and (sends(c.mcp), sends(c.second)) == (1, 1)


@pytest.mark.parametrize("second", [ConnectionError("nothing there"), False])
def test_without_a_second_browser_the_forms_go_one_after_another(env, feed, second):
    with env[0](BLANK, second=second) as c:
        begin(c, env, [simple] * 3, JOBS[:3])
        for company in ("Acme", "Beta", "Gamma"):
            s = until(c, at(company))
            time.sleep(0.3)
            c.post("/api/auto/reply", json={"approve": True})
        s = until(c, lambda s: s["phase"] == "done" and not s["busy"])
        assert "3 sent, 0 not sent" in s["message"] and opened(c.mcp) == ["acme", "beta", "gamma"] and not c.second.calls


def test_a_job_that_closed_is_passed_over_at_once(env, feed):
    closed = FakePage(url="https://job-boards.greenhouse.io/beta?error=true", title="Jobs at Beta", heading="Current openings",
                      texts=["The job you are looking for is no longer open."], elements=[])
    with env[0](BLANK, second=True) as c:
        begin(c, env, [simple, lambda job: closed, simple], JOBS[:3])
        until(c, at("Acme"))
        until(c, next_ready("Beta"))
        c.post("/api/auto/reply", json={"approve": True})
        s = until(c, at("Gamma"))
        assert [(r["company"], r["sent"]) for r in s["results"]] == [("Acme", True), ("Beta", False)] and "closed" in s["results"][1]["message"]


def test_the_user_s_control_of_one_window_leaves_the_other_alone(env, feed):
    with env[0](BLANK, second=True) as c:
        begin(c, env, [asking] * 2, JOBS[:2])
        until(c, at("Acme", "ask"))
        until(c, next_ready("Beta"))
        assert c.post("/api/auto/control", json={"action": "take"}).status_code == 200
        before = len(c.mcp.calls)
        c.mcp.page.find("e3").value = "I typed it myself"
        time.sleep(0.4)
        assert len(c.mcp.calls) == before, "nothing happens in the user's window"
        assert c.post("/api/auto/control", json={"action": "resume"}).status_code == 200
        s = until(c, at("Acme"))
        assert next(f["value"] for f in s["interrupt"]["filled"] + s["interrupt"].get("on_page", []) if f["label"] == NOTICE) == "I typed it myself"


def test_after_a_restart_the_form_filled_ahead_is_no_duplicate(env, feed):
    with env[0](BLANK, second=True) as c:
        begin(c, env, [simple] * 2, JOBS[:2])
        until(c, at("Acme"))
        until(c, next_ready("Beta"))
    with env[0](BLANK, second=True, blank=True) as c:
        for browser in (c.mcp, c.second):
            browser.pages.update({j.url: simple(j) for j in JOBS[:2]})
        until(c, at("Acme"))
        until(c, next_ready("Beta"))
        c.post("/api/auto/reply", json={"approve": True})
        s = until(c, at("Beta"))
        c.post("/api/auto/reply", json={"approve": True})
        s = until(c, lambda s: s["phase"] == "done" and not s["busy"])
        assert [r["sent"] for r in s["results"]] == [True, True], s["results"]


def test_two_forms_for_the_user_s_own_chrome_do_not_mix(env, feed):
    """Two Lever jobs in a row: the second is filled while the first one waits in the user's Chrome."""
    with env[0](BLANK, second=True) as c:
        rt = c.app.state.autopilot.rt
        rt.own.hosts = frozenset({"job-boards.greenhouse.io"})
        rt.own._opener = lambda url: opened_there.append(url)
        opened_there = []
        rt.own.heard(rt.own.version())
        begin(c, env, [simple] * 2, JOBS[:2])
        until(c, at("Acme", "ask"))
        until(c, next_ready("Beta"))
        assert rt.own.form["url"] == JOBS[0].url and opened_there == [JOBS[0].url], "the first one stays the one that waits"
        c.post("/api/auto/own", json={"action": "sent"})
        until(c, at("Beta", "ask"))
        assert rt.own.form["url"] == JOBS[1].url and opened_there == [j.url for j in JOBS[:2]]
        assert sends(c.mcp) == sends(c.second) == 0, "the app presses nothing for these"


def test_faults_in_the_second_browser_stop_it_not_the_round(env, feed, monkeypatch):
    with env[0](BLANK, second=True) as c:
        async def broken(name, arguments):
            raise RuntimeError("Target page, context or browser has been closed")

        begin_calls = c.second.call
        monkeypatch.setattr(c.second, "call", broken)
        begin(c, env, [simple] * 3, JOBS[:3])
        for company in ("Acme", "Beta", "Gamma"):
            until(c, at(company))
            time.sleep(0.3)
            c.post("/api/auto/reply", json={"approve": True})
        s = until(c, lambda s: s["phase"] == "done" and not s["busy"])
        assert "3 sent, 0 not sent" in s["message"], s["results"]
        assert c.app.state.autopilot._ahead_faults == service.AHEAD_FAULTS and begin_calls is not None


# ------------------------------------------------------------------ with two real browsers


@pytest.mark.integration
def test_the_next_form_is_there_at_once_with_two_real_browsers(pg, tmp_path):
    """Two services like the launcher's, each with its own Chromium and profile. Three Greenhouse-like forms, sent one after
    another; the time from the user's press to the next review is measured."""
    import http.server
    import json
    import os
    import shutil
    import subprocess
    import threading
    from functools import partial
    from pathlib import Path

    import httpx
    import uvicorn
    from langgraph.checkpoint.memory import InMemorySaver

    from app.api.main import create_app
    from app.api.runtime import Runtime
    from app.browser.mcp_client import connect
    from app.config import get_settings
    from app.launcher import mcp_command
    from app.profile.models import CandidateFact, FactKey, FactStatus
    from app.storage.repository import save_fact, upsert_job
    from tests.conftest import PG_DSN
    from tests.docs_fixtures import RESUME_LINES, write_pdf

    extra = os.environ.get("AJA_TEST_MCP_ARGS", "").split()
    npx = os.environ.get("AJA_TEST_NPX") or shutil.which("npx")
    if not extra or not npx:
        pytest.skip("needs a Chromium for the browser services: AJA_TEST_MCP_ARGS")
    pages = Path(__file__).parent.parent / "test-pages" / "boards"
    sent = []

    class Site(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path.startswith("/sent/"):
                sent.append(self.path.removeprefix("/sent/"))
                body = b"<title>Thank you</title><h1>Thank you for applying</h1><p>Your application has been received.</p>"
            elif self.path.split("/")[1] in {"one", "two", "three"}:
                body = (pages / "ahead.html").read_bytes().replace(b"COMPANY", self.path.split("/")[1].encode())
            else:
                return super().do_GET()
            self.send_response(200)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), partial(Site, directory=str(pages)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{server.server_port}"
    schema = pg.execute("SELECT current_schema() AS s").fetchone()["s"]
    dsn = f"{PG_DSN}?options=-csearch_path%3D{schema},public"
    first = get_settings().model_copy(update={"state_dir": tmp_path / "state", "database_url": dsn, "chrome_extension_dir": tmp_path / "ext", "fill_real_sites": True, "ui_dist": tmp_path / "no-ui",
                                              "upload_root": tmp_path / "docs", "screenshot_dir": tmp_path / "shots", "log_dir": tmp_path / "logs", "browser_profile_dir": tmp_path / "profile",
                                              "mcp_port": 8961, "mcp_url": "http://127.0.0.1:8961/mcp", "second_mcp_port": 8962})
    for folder in (first.upload_root, first.screenshot_dir):
        folder.mkdir(parents=True)
    services = [subprocess.Popen(mcp_command(s, npx) + extra, cwd=first.upload_root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                for s in (first, first.for_second_browser())]
    facts = {FactKey.FULL_NAME: "Asha Rao", FactKey.EMAIL: "asha@example.com", FactKey.PHONE: "9000000001", FactKey.CURRENT_CITY: "Bangalore", FactKey.CURRENT_COMPANY: "Initech",
             FactKey.NOTICE_PERIOD_DAYS: 60, FactKey.TOTAL_EXPERIENCE_YEARS: 2.4, FactKey.SKILLS: ["Java", "Spring Boot"], FactKey.GENDER: "Female"}
    for key, value in facts.items():
        save_fact(pg, CandidateFact(key=key, value=value, status=FactStatus.VERIFIED, source="user:synthetic"))
    names = ["one", "two", "three"]
    ids = [upsert_job(pg, source=f"greenhouse:{n}", source_job_id=str(i), url=f"{site}/{n}/jobs/{i}", company=n.title(), title="Backend Engineer", location="Bengaluru", description="Java")
           for i, n in enumerate(names, 1)]
    pg.commit()

    async def make_runtime():
        return Runtime(first, dsn=dsn, mcp_connect=lambda: connect(first.mcp_url), llm=None, embedder=None, vision=None, checkpointer=InMemorySaver(),
                       second_connect=(lambda: connect(first.for_second_browser().mcp_url)) if os.environ.get("AJA_TEST_ONE_BROWSER") != "1" else None)

    app = create_app(make_runtime)
    api = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=api.run, daemon=True)
    thread.start()
    try:
        for url in (first.mcp_url, first.for_second_browser().mcp_url):
            end = time.time() + 40
            while time.time() < end:
                try:
                    httpx.get(url, timeout=2)
                    break
                except httpx.TransportError:
                    time.sleep(0.3)
        while not api.started:
            time.sleep(0.05)
        c = httpx.Client(base_url=f"http://127.0.0.1:{api.servers[0].sockets[0].getsockname()[1]}", headers={"X-AJA-Token": app.state.api_token}, timeout=30)
        pdf = write_pdf(tmp_path / "Asha Rao Resume.pdf", RESUME_LINES)
        assert c.post("/api/documents", files={"file": (pdf.name, pdf.read_bytes(), "application/pdf")}, data={"kind": "resume", "title": "Resume"}).status_code == 200
        app.state.autopilot.state["found"] = {"jobs": [{"id": i, "title": "Backend Engineer", "company": n.title()} for i, n in zip(ids, names)]}
        started = time.time()
        assert c.post("/api/auto/fill", json={"jobs": ids}).status_code == 200
        waits = []
        for n in names:
            s = until(c, at(n.title(), "review", "ask"), 60)
            assert s["phase"] == "review", s["interrupt"]
            waits.append(round(time.time() - started, 1))
            shown = {f["label"].strip("* "): f["value"] for f in s["interrupt"]["filled"]}
            assert shown["Full Name"] == "Asha Rao" and shown["Notice period"] == "60 days" and shown["Gender"] == "Female", shown
            if n != "three" and os.environ.get("AJA_TEST_ONE_BROWSER") != "1":
                until(c, next_ready(names[names.index(n) + 1].title()), 60)  # the user reads the review for some seconds
            assert len(sent) == names.index(n), "nothing is sent before the press"
            started = time.time()
            c.post("/api/auto/reply", json={"approve": True})
        s = until(c, lambda s: s["phase"] == "done" and not s["busy"], 60)
        assert "3 sent, 0 not sent" in s["message"] and [x.split("?")[0] for x in sent] == names, (s["message"], sent)
        print(json.dumps({"seconds until each review": waits}))
        if os.environ.get("AJA_TEST_ONE_BROWSER") != "1":
            assert max(waits[1:]) < 6, f"the next review took {waits}"
    finally:
        api.should_exit = True
        thread.join(timeout=20)
        for p in services:
            os.killpg(p.pid, 15)
        server.shutdown()
