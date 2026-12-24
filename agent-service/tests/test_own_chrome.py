"""Forms that end in the user's own Chrome (app/browser/own_chrome.py, chrome-extension/): Lever takes no application from
an automated browser, so the app fills the form as always, presses nothing, and hands it to the extension there."""

import json
import re
import time
from pathlib import Path

import pytest

from app.autopilot import service
from app.browser import own_chrome
from app.browser.own_chrome import OwnChrome, posting
from app.discovery.boards import Board, OpenJob, Search
from app.discovery.facts import job_facts
from tests.fakes import El, FakePage
from tests.test_autopilot import env, wait_phase  # noqa: F401  (env is a fixture)
from tests.test_find import TEXT, _sends, _until_job, ready
from tests.test_workflow_product import *  # noqa: F401,F403  (fixtures)

ID, OTHER = "53987105-3d28-42b1-9132-3672abcef2aa", "0f1d2c3b-4a59-4877-9666-554433221100"
LEVER = "https://jobs.lever.co/acme"
HERE = f"{LEVER}/{ID}/apply"


def lever(n, title, company="Acme"):
    return OpenJob("lever", company.lower(), n, f"{LEVER}/{n}", title, company, "Pune, India", TEXT, facts=job_facts(TEXT, title=title, company=company, location="Pune, India"))


JOBS = [lever(ID, "Backend Engineer"), lever(OTHER, "Java Developer", "Beta")]


@pytest.fixture
def feed(monkeypatch):
    from app.discovery import boards

    monkeypatch.setattr(boards, "known_boards", lambda: [Board("lever", "acme"), Board("lever", "beta")])
    monkeypatch.setattr(boards, "search", lambda found, **k: Search(jobs=list(JOBS), looked_at=20, boards=2, failed=[]))


def page(job, *extra):
    return FakePage(url=job.form_url, title=f"{job.company} - {job.title}", heading=job.title, texts=["Pune", "Requirements: Java, Spring Boot."],
                    elements=[El("textbox", "Full name✱", "e2", required=True), *extra, El("button", "Submit application", "e9")])


class Chrome:
    """The extension in the user's Chrome, as the app sees it."""

    def __init__(self, c, version=None):
        self.c, self.rt = c, c.app.state.autopilot.rt
        self.version = version or self.rt.own.version()
        self.opened = []
        self.rt.own._opener = self.opened.append

    def says(self, what, *, key=None, **body):
        return self.c.post(f"/api/chrome/{what}", headers={"X-AJA-Chrome": key or self.rt.own.key, "Origin": "chrome-extension://abcdefghijklmnop"},
                           json={"version": self.version, **body})


def start(c, *pages, chosen=1):
    c.mcp.pages.update({p.url: p for p in pages})
    c.post("/api/auto/find")
    ids = {j["company"]: j["id"] for j in wait_phase(c, "found")["found"]["jobs"]}
    c.post("/api/auto/fill", json={"jobs": list(ids.values())[:chosen] if chosen != 1 else [ids["Acme"]]})
    return wait_phase(c, "ask", "review", "failed", "done")


def status(env, company="Acme"):
    return env[3].execute("SELECT a.status FROM applications a JOIN jobs j ON j.id = a.job_id WHERE j.company = %s ORDER BY a.id DESC LIMIT 1", (company,)).fetchone()["status"]


def test_the_form_is_handed_over_and_the_app_waits_until_it_arrived(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        chrome = Chrome(c)
        assert chrome.says("hello").json() == {"reload": False}
        form = page(JOBS[0])
        s = start(c, form)
        assert s["phase"] == "ask" and [q["key"] for q in s["interrupt"]["questions"]] == ["own_chrome"], s["message"]
        assert "takes no applications from the app's browser" in s["interrupt"]["questions"][0]["reason"] and s["interrupt"]["questions"][0]["reason"].startswith("Acme's site")
        assert s["own"]["stage"] == "opening" and chrome.opened == [HERE] and form.find("e2").value == "Demo Candidate"

        got = chrome.says("form", url=HERE, text="Acme\nThank you for your interest in Acme").json()
        assert [(b["n"], b["v"]) for b in got["form"]["boxes"]] == [("e2", "Demo Candidate")] and got["form"]["company"] == "Acme"
        assert "url" not in got["form"] and "resume_path" not in got["form"], "no paths of the user's computer go to a page"
        assert c.get("/api/auto/state").json()["phase"] == "ask", "a form that thanks for the interest hasn't arrived"
        chrome.says("said", url=HERE, filled=1, missing=[])
        assert c.get("/api/auto/state").json()["own"]["stage"] == "filled"
        chrome.says("said", url=HERE, pressed=True, text="Acme\nSending ...")
        assert c.get("/api/auto/state").json()["own"]["stage"] == "pressed"

        assert chrome.says("form", url=f"{LEVER}/{ID}/thanks", text="Application submitted!").json() == {"arrived": True, "company": "Acme"}
        s = wait_phase(c, "done", "failed")
        assert s["phase"] == "done" and status(env) == "submitted" and _sends(c) == 0, "sent by the user, never by the app"
        assert c.app.state.autopilot.rt.own.form is None and chrome.says("form", url=HERE).json()["form"] is None


def test_only_the_extension_with_the_app_s_key_gets_anything(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        chrome = Chrome(c)
        chrome.says("hello")
        start(c, page(JOBS[0]))
        assert chrome.says("form", url=HERE, key="x" * 43).status_code == 401
        assert c.post("/api/chrome/form", json={"url": HERE}).status_code == 401, "the app's own page has another key"
        assert c.post("/api/chrome/form", json={"url": HERE}, headers={"X-AJA-Chrome": chrome.rt.own.key, "Origin": "https://jobs.lever.co"}).status_code == 401, "a web page can't ask"
        for elsewhere in (f"{LEVER}/{OTHER}/apply", f"{LEVER}/{ID}", f"https://jobs.lever.example/acme/{ID}/apply", "https://jobs.lever.co/acme", ""):
            assert chrome.says("form", url=elsewhere).json()["form"] is None, elsewhere
        assert c.get("/api/auto/state", headers={"X-AJA-Token": "", "X-AJA-Chrome": chrome.rt.own.key}).status_code == 401, "and its key opens nothing else"


def test_the_first_time_the_island_says_how_to_put_the_extension_in(env, feed, monkeypatch):
    monkeypatch.setattr(service, "CHROME_ASKS_SECONDS", 0.2)
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        chrome = Chrome(c)
        s = start(c, page(JOBS[0]))
        assert s["own"]["stage"] == "setup" and not s["own"]["ready"] and not chrome.opened, "nothing is opened before it is there"
        folder = Path(s["own"]["folder"])
        assert {"manifest.json", "worker.js", "fill.js", "key.js"} <= {p.name for p in folder.iterdir()}
        assert chrome.rt.own.key in (folder / "key.js").read_text()
        chrome.says("hello")
        assert chrome.opened == [HERE] and c.get("/api/auto/state").json()["own"]["stage"] == "opening", "it goes on by itself"
        time.sleep(0.5)  # the page was opened, but nothing asked for its form: the extension is gone, or it is another Chrome
        assert c.get("/api/auto/state").json()["own"]["stage"] == "setup"


def test_a_refusal_there_is_shown_and_the_next_job_follows_after_it_went_through(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        chrome = Chrome(c)
        chrome.says("hello")
        start(c, page(JOBS[0]), page(JOBS[1]), chosen=2)
        first = c.get("/api/auto/state").json()["filling"]["company"]
        url = chrome.opened[0]
        chrome.says("form", url=url, text="Apply")
        chrome.says("said", url=url, filled=1)
        said = "There was an error verifying your application. Please try again."
        got = chrome.says("form", url=url, text=f"{said}\nApply").json()
        assert got["form"]["boxes"] and got["said"] == said, "filled again, with what the site said"
        chrome.says("said", url=url, filled=1)
        s = c.get("/api/auto/state").json()
        assert s["own"]["stage"] == "refused" and s["own"]["said"] == said and s["phase"] == "ask"
        assert c.post("/api/auto/own", json={"action": "open"}).status_code == 200 and chrome.opened == [url, url]
        assert c.post("/api/auto/own", json={"action": "sent"}).status_code == 200
        s = _until_job(c, "Beta" if first == "Acme" else "Acme")
        assert s["results"][0]["sent"] and status(env, first) == "submitted" and len(chrome.opened) == 3
        assert c.post("/api/auto/skip", json={}).status_code == 200
        s = wait_phase(c, "done")
        assert not s["results"][1]["sent"] and chrome.rt.own.form is None and "1 sent, 1 not sent" in s["message"]


def test_a_newer_extension_is_loaded_once_and_the_page_opened_again(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        chrome = Chrome(c)
        chrome.says("hello")
        chrome.version = "0.1"
        start(c, page(JOBS[0]))
        assert chrome.says("form", url=HERE).json() == {"form": None, "reload": True}
        chrome.version = chrome.rt.own.version()
        chrome.says("hello")
        assert chrome.opened == [HERE, HERE] and chrome.says("form", url=HERE).json()["form"]
        chrome.version = "0.1"  # loaded from an old folder: told once, never in a circle
        assert not chrome.says("hello").json()["reload"] and chrome.says("form", url=HERE).json()["form"]


def test_a_restart_keeps_the_form_that_waits_there(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        chrome = Chrome(c)
        chrome.says("hello")
        start(c, page(JOBS[0]))
        chrome.says("form", url=HERE, text="Apply")
        chrome.says("said", url=HERE, filled=1)
        key = chrome.rt.own.key
    with env[0](FakePage(url="about:blank", title="", elements=[]), blank=True) as c:
        chrome = Chrome(c)
        s = c.get("/api/auto/state").json()
        assert s["phase"] == "ask" and s["own"]["stage"] == "filled" and s["own"]["ready"] and not chrome.opened, "the page there is still open: it isn't opened twice"
        assert chrome.rt.own.key == key and chrome.says("form", url=HERE).json()["form"]["boxes"]
        chrome.says("form", url=f"{LEVER}/{ID}/thanks")
        assert wait_phase(c, "done", "failed")["phase"] == "done" and status(env) == "submitted"


@pytest.mark.parametrize("url, found", [
    (HERE, ("jobs.lever.co", ID)), (f"{LEVER}/{ID}/thanks", ("jobs.lever.co", ID)), (f"https://jobs.ashbyhq.com/acme/{ID}/application", ("jobs.ashbyhq.com", ID)),
    ("https://job-boards.greenhouse.io/acme/jobs/7693789", ("greenhouse.io", "7693789")), ("https://job-boards.greenhouse.io/embed/job_app?for=acme&token=8405589", ("greenhouse.io", "8405589")),
    ("https://boards.greenhouse.io/embed/job_app/confirmation?for=acme&token=8405589", ("greenhouse.io", "8405589")), ("https://jobs.lever.co/acme", None), (None, None)])
def test_which_posting_a_page_belongs_to(url, found):
    assert posting(url) == found


def test_only_web_pages_are_opened(monkeypatch, tmp_path):
    for bad in ("file:///C:/x", "javascript:alert(1)", "chrome://extensions", "--load-extension=x"):
        with pytest.raises(ValueError):
            own_chrome.open_in_chrome(bad)
    own = OwnChrome(tmp_path / "state", tmp_path / "ext", port=8000)
    assert not own.takes("https://job-boards.greenhouse.io/acme/jobs/1") and own.takes(HERE) and not own.takes("https://evil.example/jobs.lever.co")


def test_the_extension_presses_nothing_and_asks_for_little():
    """What the user agrees to when they put it in: job pages and the app on this computer, nothing else."""
    manifest = json.loads((own_chrome.SOURCE / "manifest.json").read_text())
    assert manifest["host_permissions"] == ["http://127.0.0.1/*"] and "permissions" not in manifest
    hosts = {re.match(r"https://([^/]+)/", m)[1] for script in manifest["content_scripts"] for m in script["matches"]}
    assert own_chrome.HOSTS <= hosts and all(h.endswith((".lever.co", ".ashbyhq.com", ".greenhouse.io")) for h in hosts)
    script = (own_chrome.SOURCE / "fill.js").read_text()
    assert not re.search(r"\.submit\(|requestSubmit|captcha[^\n]*click|webdriver", script)
    assert (own_chrome.SOURCE / "key.js").exists() is False, "the key is only written on the user's computer"


# ------------------------------------------------------------------ the whole way, with two real browsers


class Site:
    """A company's page on Lever, served here: the form, its thank-you page, and a first answer that refuses."""

    def __init__(self, refuse=0):
        import http.server
        import threading

        boards = Path(__file__).parent.parent / "test-pages" / "boards"
        form = re.sub(r"<script>.*</script>", "<script src='/lever_own.js'></script>", (boards / "lever.html").read_text(encoding="utf-8"), flags=re.S).replace('action="/sent"', "")
        self.posts, self.refuse = [], refuse
        site = self

        class Page(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _send(self, body, kind="text/html", code=200, **headers):
                self.send_response(code)
                for name, value in {"content-type": f"{kind}; charset=utf-8", **headers}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body.encode("utf-8"))

            def do_GET(self):
                if self.path == "/lever_own.js":
                    return self._send((boards / "lever_own.js").read_text(encoding="utf-8"), "text/javascript")
                if self.path == f"/acme/{ID}/thanks":
                    return self._send("<title>Acme</title><h2>SDE I</h2><h3>Application submitted!</h3>")
                return self._send(form if self.path == f"/acme/{ID}/apply" else "", code=200 if self.path.startswith(f"/acme/{ID}") else 404)

            def do_POST(self):
                site.posts.append(self.rfile.read(int(self.headers["content-length"])).decode("latin1"))
                if site.refuse:
                    site.refuse -= 1
                    return self._send(form.replace("<form", "<p>There was an error verifying your application. Please try again.</p><form", 1))
                self._send("", code=302, location=f"/acme/{ID}/thanks")

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/acme/{ID}/apply"


@pytest.mark.integration
@pytest.mark.parametrize("refuse", [0, 1])
def test_the_whole_way_with_two_browsers(pg, tmp_path, refuse):
    """The app fills the form in its own browser and never presses Submit; the extension fills the same form in the user's Chrome;
    the user presses Submit there; the app sees that it arrived. The second time the site refuses once, as Hevo Data's did."""
    import os
    import shutil
    import socket
    import subprocess
    import threading

    import httpx
    import uvicorn
    from langgraph.checkpoint.memory import InMemorySaver

    from app.api.main import create_app
    from app.api.runtime import Runtime
    from app.browser.mcp_client import connect
    from app.config import get_settings
    from app.profile.models import CandidateFact, FactKey, FactStatus
    from app.profile.store import set_preference
    from app.storage.repository import save_fact, upsert_job
    from tests.conftest import PG_DSN
    from tests.docs_fixtures import write_pdf
    from tests.test_autopilot import RESUME_LINES

    core, args = os.environ.get("AJA_TEST_PLAYWRIGHT"), os.environ.get("AJA_TEST_MCP_ARGS", "").split()
    if not core or "--executable-path" not in args:
        pytest.skip("needs playwright-core and a Chromium: AJA_TEST_PLAYWRIGHT, AJA_TEST_MCP_ARGS")
    chromium = args[args.index("--executable-path") + 1]
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    site = Site(refuse)
    schema = pg.execute("SELECT current_schema() AS s").fetchone()["s"]
    dsn = f"{PG_DSN}?options=-csearch_path%3D{schema},public"
    settings = get_settings().model_copy(update={"state_dir": tmp_path / "state", "database_url": dsn, "api_port": port, "chrome_extension_dir": tmp_path / "ext", "fill_real_sites": True,
                                                 "ui_dist": tmp_path / "no-ui", "upload_root": Path(os.environ.get("AJA_TEST_UPLOAD_ROOT") or get_settings().upload_root)})
    facts = {FactKey.FULL_NAME: "Asha Rao", FactKey.EMAIL: "asha@example.com", FactKey.PHONE: "9000000001", FactKey.CURRENT_CITY: "Bangalore", FactKey.CURRENT_COMPANY: "Initech",
             FactKey.LINKEDIN_URL: "https://www.linkedin.com/in/asha", FactKey.CURRENT_CTC: "6.5 LPA", FactKey.NOTICE_PERIOD_DAYS: 60, FactKey.TOTAL_EXPERIENCE_YEARS: 2.4, FactKey.SKILLS: ["Java", "Spring Boot"]}
    for key, value in facts.items():
        save_fact(pg, CandidateFact(key=key, value=value, status=FactStatus.VERIFIED, source="user:synthetic"))
    set_preference(pg, "preferred_locations", ["Bangalore"])
    job = upsert_job(pg, source="lever:acme", source_job_id=ID, url=site.url.removesuffix("/apply"), company="Acme", title="SDE I", location="Bengaluru", description=TEXT)
    pg.execute("UPDATE jobs SET apply_url = %s WHERE id = %s", (site.url, job))
    pg.commit()

    async def make_runtime():
        return Runtime(settings, dsn=dsn, mcp_connect=lambda: connect(os.environ.get("AJA_MCP_URL", "http://127.0.0.1:8931/mcp")), llm=None, embedder=None, vision=None, checkpointer=InMemorySaver())

    app = create_app(make_runtime)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    c = httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"X-AJA-Token": app.state.api_token}, timeout=30)
    users = []
    try:
        end = time.time() + 30
        while not server.started and time.time() < end:
            time.sleep(0.1)
        own = app.state.autopilot.rt.own
        own.hosts = frozenset({"127.0.0.1"})
        folder = tmp_path / "ext-here"
        shutil.copytree(own.folder, folder)
        manifest = json.loads((folder / "manifest.json").read_text())
        manifest["content_scripts"][0]["matches"].append("http://127.0.0.1/*")  # the test's page isn't on lever.co
        (folder / "manifest.json").write_text(json.dumps(manifest))
        own._opener = lambda url: users.append(subprocess.Popen(["node", str(own_chrome.SOURCE / "test" / "user.cjs"), core, chromium, str(folder), str(tmp_path / f"chrome-{len(users)}"), url,
                                                                 os.environ.get("AJA_TEST_PICTURE", "")], stdout=subprocess.PIPE, text=True))
        own.heard()
        pdf = write_pdf(tmp_path / "Asha Rao Resume.pdf", RESUME_LINES)
        assert c.post("/api/documents", files={"file": (pdf.name, pdf.read_bytes(), "application/pdf")}, data={"kind": "resume", "title": "Resume"}).status_code == 200
        app.state.autopilot.state["found"] = {"jobs": [{"id": job, "title": "SDE I", "company": "Acme"}]}  # as the search leaves it
        started = time.time()
        assert c.post("/api/auto/fill", json={"jobs": [job]}).status_code == 200, c.get("/api/auto/state").json()
        stages, asked = [], []
        while time.time() < started + 100:
            s = c.get("/api/auto/state").json()
            stage = (s.get("own") or {}).get("stage")
            if stage and stage not in stages:
                stages.append(stage)
            if s["phase"] == "ask" and not s["busy"] and s["interrupt"]["questions"][0]["key"] != "own_chrome":
                now = [(q["ref"], q["label"], "2 - 3 years of experience" if "years" in q["label"] else "Yes") for q in s["interrupt"]["questions"]]
                assert not {label for _, label, _ in now} & set(asked), f"asked twice: {now}"
                asked += [label for _, label, _ in now]
                assert c.post("/api/auto/reply", json={"answers": {ref: answer for ref, _, answer in now}}).status_code == 200
            if s["phase"] in {"done", "failed", "review"} and not s["busy"]:
                break
            time.sleep(0.25)
        there = json.loads(users[0].communicate(timeout=30)[0]) if users else {}
        assert s["phase"] == "done", (s["phase"], s["message"], stages, asked, there)
        assert "error" not in there and there["end"].endswith("/thanks") and len(there["rounds"]) == 1 + refuse, there
        for seen in there["rounds"]:
            assert (seen["name"], seen["email"], seen["phone"], seen["org"], seen["urls[LinkedIn]"]) == ("Asha Rao", "asha@example.com", "9000000001", "Initech", "https://www.linkedin.com/in/asha"), "not what the site read from the resume"
            assert seen["location"].startswith("Bengaluru") and json.loads(seen["selectedLocation"])["name"].startswith("Bengaluru")
            assert "6.5" in seen["cards[a][field0]"] and "60" in seen["cards[a][field1]"] and seen["cards[a][field3]"] == "2" and seen["resume"].endswith(".pdf")
            assert "cards[b][field0]" not in seen, "a statement is the user's to tick"
        assert len(site.posts) == 1 + refuse and all('name="cards[a][field3]"' in p and "%PDF" in p for p in site.posts), "one application for each press of the user"
        assert ("refused" in stages) == bool(refuse) and stages[0] == "opening"
        assert pg.execute("SELECT status FROM applications").fetchone()["status"] == "submitted"
        print(json.dumps({"app": round(time.time() - started, 1), "there": there["seconds"], "asked": asked, "stages": stages}))
    finally:
        for u in users:
            u.kill()
        c.close()
        server.should_exit = True
        thread.join(timeout=15)
        site.server.shutdown()
