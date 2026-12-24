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
        assert c.get("/api/auto/state").json()["helper"] == str(chrome.rt.own.folder), "it can be put in before the first form"
        s = start(c, page(JOBS[0]))
        assert s["own"]["stage"] == "setup" and not s["own"]["ready"] and not chrome.opened, "nothing is opened before it is there"
        folder = Path(s["own"]["folder"])
        assert {"manifest.json", "worker.js", "fill.js", "key.js"} <= {p.name for p in folder.iterdir()}
        assert chrome.rt.own.key in (folder / "key.js").read_text()
        chrome.says("hello")
        assert chrome.opened == [HERE] and c.get("/api/auto/state").json()["own"]["stage"] == "opening", "it goes on by itself"
        assert c.get("/api/auto/state").json()["helper"] == ""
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


def test_an_older_helper_gets_only_what_it_knows(env, greenhouse):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        chrome = Chrome(c, version="1.0.7")
        assert chrome.says("hello").json() == {"reload": True}
        assert start(c, page(greenhouse[0]))["phase"] == "review" and not chrome.opened, "it is there, but it may not know this site yet"
        c.post("/api/auto/skip", json={})
        wait_phase(c, "done")
        chrome.version = chrome.rt.own.version()
        assert chrome.says("hello").json() == {"reload": False} and chrome.rt.own.takes(greenhouse[0].url)


def test_a_change_to_the_helper_always_has_a_new_number(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    for name in own_chrome.FILES:
        (source / name).write_bytes((own_chrome.SOURCE / name).read_bytes())
    monkeypatch.setattr(own_chrome, "SOURCE", source)
    own = OwnChrome(tmp_path / "state", tmp_path / "ext", port=8000)
    own.install()
    in_chrome = lambda: json.loads((tmp_path / "ext" / "manifest.json").read_text())["version"]  # noqa: E731
    first = in_chrome()
    assert first == own.version() and first.startswith("1.0.") and all(int(n) < 65536 for n in first.split("."))
    own.heard(first)
    assert not own.old(first) and own.takes("https://job-boards.greenhouse.io/acme/jobs/8165441")
    (source / "fill.js").write_text("// changed", encoding="utf-8")
    own.install()
    assert in_chrome() == own.version() != first and (tmp_path / "ext" / "fill.js").read_text() == "// changed"
    again = OwnChrome(tmp_path / "state", tmp_path / "ext", port=8000)
    assert again.ready and not again.takes("https://job-boards.greenhouse.io/acme/jobs/8165441") and again.takes(HERE), "after a restart it still knows which one is in Chrome"
    assert again.old(first) and not again.old(first)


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


# ------------------------------------------------------------------ Greenhouse: there when it is the shorter way


GH = "https://job-boards.greenhouse.io"


@pytest.fixture
def greenhouse(monkeypatch):
    from app.discovery import boards

    jobs = [OpenJob("greenhouse", c.lower(), n, f"{GH}/{c.lower()}/jobs/{n}", "Backend Engineer", c, "Pune, India", TEXT, facts=job_facts(TEXT, title="Backend Engineer", company=c, location="Pune, India"))
            for c, n in (("Acme", "8165441"), ("Beta", "8165442"))]
    monkeypatch.setattr(boards, "known_boards", lambda: [Board("greenhouse", "acme"), Board("greenhouse", "beta")])
    monkeypatch.setattr(boards, "search", lambda found, **k: Search(jobs=list(jobs), looked_at=20, boards=2, failed=[]))
    return jobs


def test_greenhouse_is_sent_from_the_app_until_the_helper_is_there(env, greenhouse):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        chrome = Chrome(c)
        s = start(c, *map(page, greenhouse), chosen=2)
        assert s["phase"] == "review" and not chrome.opened, "without the helper nothing changes"
        c.post("/api/auto/skip", json={})
        _until_job(c, "Beta")
        c.post("/api/auto/skip", json={})
        wait_phase(c, "done")
        chrome.says("hello")
        c.post("/api/auto/find")
        env[3].execute("UPDATE applications SET status = 'failed'")
        env[3].commit()
        s = start(c, *map(page, greenhouse))
        assert s["phase"] == "ask" and s["own"]["or_here"] is True and chrome.opened == [greenhouse[0].url] and _sends(c) == 0
        got = chrome.says("form", url=f"{greenhouse[0].url}?utm=1").json()
        assert got["form"]["boxes"] and chrome.says("form", url=greenhouse[1].url).json()["form"] is None
        assert chrome.says("said", url=f"{greenhouse[0].url}/confirmation", pressed=True, text="Thank you for applying").json()["arrived"] is True
        assert "Submitted" in wait_phase(c, "done", "failed")["message"] and status(env) == "submitted" and _sends(c) == 0


def test_the_user_can_send_it_from_the_app_after_all(env, greenhouse):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        chrome = Chrome(c)
        chrome.says("hello")
        form = page(greenhouse[0])
        form.elements[-1].on_click = lambda p: p.texts.append("Thank you for applying")
        assert start(c, form)["phase"] == "ask"
        assert c.post("/api/auto/own", json={"action": "here"}).status_code == 200
        s = wait_phase(c, "review", "failed", "done")
        assert s["phase"] == "review" and s["interrupt"]["kind"] == "approve_submit" and _sends(c) == 0, "the user still approves it first"
        assert chrome.says("form", url=greenhouse[0].url).json()["form"] is None, "it isn't offered in Chrome any more"
        c.post("/api/auto/reply", json={"approve": True})
        assert "Submitted" in wait_phase(c, "done", "failed", "ask")["message"] and _sends(c) == 1


def test_lever_can_only_be_sent_from_the_user_s_chrome(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        chrome = Chrome(c)
        chrome.says("hello")
        s = start(c, page(JOBS[0]))
        assert s["phase"] == "ask" and s["own"]["or_here"] is False
        c.post("/api/auto/own", json={"action": "here"})
        s = wait_phase(c, "ask", "review", "failed", "done")
        assert s["phase"] == "ask" and s["interrupt"]["questions"][0]["key"] == "own_chrome" and _sends(c) == 0


def test_what_the_user_changes_there_is_remembered(env, feed):
    with env[0](FakePage(url="http://127.0.0.1/", title="", elements=[])) as c:
        ready(c, env)
        chrome = Chrome(c)
        chrome.says("hello")
        start(c, page(JOBS[0]))
        changed = [{"l": "Notice period", "v": "45 days"}, {"l": "Are you open to night shifts?", "v": "No"}, {"l": "Password", "v": "secret1"}]
        assert chrome.says("said", url=HERE.replace(ID, OTHER), changed=changed).json() == {} and not c.get("/api/memory").json()["answers"], "only for the form that waits"
        chrome.says("said", url=HERE, changed=changed)
        chrome.says("said", url=HERE, changed=changed)  # pressed a second time after a refusal
        known = c.get("/api/memory").json()
        assert next(f["value"] for f in known["facts"] if f["key"] == "notice_period_days") == "45" and [a["answer"] for a in known["answers"]] == ["No"]
        saved = c.get("/api/auto/state").json()["saved"]
        assert "Password" not in saved and len(saved) == len(set(saved)) and c.get("/api/auto/state").json()["phase"] == "ask"


def test_what_a_list_shows_is_copied_and_nothing_else_gets_in():
    from app.browser.observer import parse_console

    boxes = [{"t": "pick", "i": "country", "n": "", "l": "Country", "v": ["+91"], "f": "in"}, {"t": "pick", "i": "other", "v": ["+1"], "f": "u<s"}, {"t": "pick", "i": "q", "l": "Languages", "v": ["Java", "Kotlin", ""]}, {"t": "pick", "i": "empty", "v": []},
             {"t": "pick", "i": "odd", "v": "text"}, {"t": "text", "i": "phone", "l": "Phone", "v": "9", "k": 2}, {"t": "script", "v": "x"}, "junk", {"t": "text", "i": "blank", "v": ""}, {"t": "check", "n": "agree", "v": ""}]
    got = parse_console("[INFO] [AJA-FORM] " + json.dumps({"path": "/acme/jobs/1", "boxes": boxes, "t": 1}) + " @ x").form["boxes"]
    assert [(b.get("i") or b["n"], b.get("v")) for b in got] == [("country", ["+91"]), ("other", ["+1"]), ("q", ["Java", "Kotlin"]), ("phone", "9"), ("agree", None)] and got[3]["k"] == 2
    assert got[0]["f"] == "in" and "f" not in got[1]


# ------------------------------------------------------------------ the whole way, with two real browsers


def _tools():
    import os

    core, args = os.environ.get("AJA_TEST_PLAYWRIGHT"), os.environ.get("AJA_TEST_MCP_ARGS", "").split()
    if not core or "--executable-path" not in args:
        pytest.skip("needs playwright-core and a Chromium: AJA_TEST_PLAYWRIGHT, AJA_TEST_MCP_ARGS")
    return core, args[args.index("--executable-path") + 1]


@pytest.mark.integration
def test_a_newer_helper_reaches_a_chrome_that_is_open(tmp_path):
    import subprocess

    done = subprocess.run(["node", str(own_chrome.SOURCE / "test" / "update.cjs"), *_tools(), str(own_chrome.SOURCE), str(tmp_path)], capture_output=True, text=True, timeout=60)
    assert json.loads(done.stdout) == [["hello", "", "1.0.1"], ["form", "first", "1.0.1"], ["hello", "", "1.0.2"], ["form", "second", "1.0.2"]], "the second site was new"


class Site:
    """A company's page on Lever, served here: the form, its thank-you page, and a first answer that refuses."""

    def __init__(self, refuse=0, built=None, breaks=()):
        """``built``: the folder with the Greenhouse-like page; without it, the Lever-like one. ``breaks``: the uploads, by
        their number, during which the line breaks."""
        import http.server
        import threading

        boards = Path(__file__).parent.parent / "test-pages" / "boards"
        form = re.sub(r"<script>.*</script>", "<script src='/lever_own.js'></script>", (boards / "lever.html").read_text(encoding="utf-8"), flags=re.S).replace('action="/sent"', "")
        form = form.replace("</style>", ".visible-resume-upload{text-transform:uppercase}</style>")  # as on the real one: the file's name shows in capitals
        self.posts, self.refuse, self.uploads = [], refuse, 0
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
                if built:
                    if self.path == "/form.js":
                        return self._send((built / "form.js").read_text(encoding="utf-8"), "text/javascript")
                    return self._send((built / "form.html").read_text(encoding="utf-8") if self.path == "/acme/jobs/8165441" else "", code=200 if self.path.startswith("/acme/jobs/8165441") else 404)
                if self.path == "/lever_own.js":
                    return self._send((boards / "lever_own.js").read_text(encoding="utf-8"), "text/javascript")
                if self.path == f"/acme/{ID}/thanks":
                    return self._send("<title>Acme</title><h2>SDE I</h2><h3>Application submitted!</h3>")
                return self._send(form if self.path == f"/acme/{ID}/apply" else "", code=200 if self.path.startswith(f"/acme/{ID}") else 404)

            def do_POST(self):
                if self.path == "/upload":
                    self.rfile.read(int(self.headers["content-length"]))
                    site.uploads += 1
                    if site.uploads in breaks:
                        self.close_connection = True
                        return self.connection.shutdown(2)  # no answer at all
                    return self._send("", "text/xml", 201)
                site.posts.append(self.rfile.read(int(self.headers["content-length"])).decode("latin1"))
                if built:
                    return self._send("{}", "application/json")
                if site.refuse:
                    site.refuse -= 1
                    return self._send(form.replace("<form", "<p>There was an error verifying your application. Please try again.</p><form", 1))
                self._send("", code=302, location=f"/acme/{ID}/thanks")

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/acme/" + ("jobs/8165441" if built else f"{ID}/apply")


@pytest.mark.integration
@pytest.mark.parametrize("kind, refuse, breaks", [("lever", 0, ()), ("lever", 1, ()), ("greenhouse", 0, ()), ("greenhouse", 0, (1, 3))])
def test_the_whole_way_with_two_browsers(pg, tmp_path, kind, refuse, breaks):
    """The app fills the form in its own browser and never presses Submit; the extension fills the same form in the user's Chrome;
    the user presses Submit there; the app sees that it arrived. Lever's: once taken, and once refused first, as real ones were.
    Greenhouse's: drawn by the server and brought to life later, with the real react-select. Once more with a line that breaks
    during the first upload in each browser, which leaves the real page waiting forever."""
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

    core, chromium = _tools()
    built = None
    if kind == "greenhouse":
        modules = os.environ.get("AJA_TEST_REACT")
        if not modules:
            pytest.skip("needs react, react-dom, react-select and esbuild: AJA_TEST_REACT")
        built = tmp_path / "page"
        built.mkdir()
        subprocess.run(["node", str(own_chrome.SOURCE / "test" / "page.cjs"), modules, str(Path(__file__).parent.parent / "test-pages" / "boards" / "greenhouse_react.jsx"), str(built)], check=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    site = Site(refuse, built, breaks)
    schema = pg.execute("SELECT current_schema() AS s").fetchone()["s"]
    dsn = f"{PG_DSN}?options=-csearch_path%3D{schema},public"
    settings = get_settings().model_copy(update={"state_dir": tmp_path / "state", "database_url": dsn, "api_port": port, "chrome_extension_dir": tmp_path / "ext", "fill_real_sites": True,
                                                 "ui_dist": tmp_path / "no-ui", "upload_root": Path(os.environ.get("AJA_TEST_UPLOAD_ROOT") or get_settings().upload_root)})
    facts = {FactKey.FULL_NAME: "Asha Rao", FactKey.EMAIL: "asha@example.com", FactKey.PHONE: "9000000001", FactKey.CURRENT_CITY: "Bangalore", FactKey.CURRENT_COMPANY: "Initech",
             FactKey.LINKEDIN_URL: "https://www.linkedin.com/in/asha", FactKey.CURRENT_CTC: "8.4 LPA", FactKey.NOTICE_PERIOD_DAYS: 60, FactKey.TOTAL_EXPERIENCE_YEARS: 2.4, FactKey.SKILLS: ["Java", "Spring Boot"],
             FactKey.OVER_18: "Yes", FactKey.GENDER: "Female"}
    for key, value in facts.items():
        save_fact(pg, CandidateFact(key=key, value=value, status=FactStatus.VERIFIED, source="user:synthetic"))
    set_preference(pg, "preferred_locations", ["Bangalore"])
    from datetime import date

    from app.profile.store import ProfileItem, save_item
    save_item(pg, ProfileItem(kind="experience", title="Software Engineer", organization="Initech", start_date=date(2024, 8, 12), is_current=True, skills=["Java"], status=FactStatus.VERIFIED, source="user:synthetic"))
    job = upsert_job(pg, source=f"{kind}:acme", source_job_id=ID, url=site.url.removesuffix("/apply"), company="Acme", title="SDE I", location="Bengaluru", description=TEXT)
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
        typed = {"greenhouse": {"#start-date-year-0": "2023", "#question_4": "https://www.linkedin.com/in/asha-new"}, "lever": {'[name="cards[a][field0]"]': "9 LPA"}}[kind]  # the user corrects something there
        own._opener = lambda url: users.append(subprocess.Popen(["node", str(own_chrome.SOURCE / "test" / "user.cjs"), core, chromium, str(folder), str(tmp_path / f"chrome-{len(users)}"), url,
                                                                 os.environ.get("AJA_TEST_PICTURE", "")], stdout=subprocess.PIPE, text=True, env={**os.environ, "USER_TYPES": json.dumps(typed)}))
        own.heard(own.version())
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
        assert "error" not in there and there["end"].endswith(("/thanks", "/confirmation")) and len(there["rounds"]) == 1 + refuse, there
        if kind == "greenhouse":
            seen, post = there["rounds"][0], json.loads(site.posts[0])
            want = {"first_name": "Asha", "last_name": "Rao", "email": "asha@example.com", "phone": "90000 00001", "country": "+91", "candidate-location": "Bangalore, Karnataka, India", "company-name-0": "Initech",
                    "title-0": "Software Engineer", "start-date-month-0": "August", "start-date-year-0": "2024", "question_1": "60 days", "question_2": "Java", "question_3": "Yes",
                    "question_4": "https://www.linkedin.com/in/asha", "gender": "Female"}
            assert {k: seen.get(k) for k in want} == want
            assert "consent" not in seen and post["consent"] is True and post["trusted"] is True, "the statement and the press are the user's"
            assert post["country"] == "India +91" and post["cover_letter"] is None and site.uploads == 2 + len(breaks), "the right country behind the +91, and the resume in its own box only"
            assert post["question_2"] == ["Java"] and post["candidate-location"] == want["candidate-location"] and post["resume"].endswith(".pdf"), post
        for seen in there["rounds"] if kind == "lever" else ():
            assert (seen["name"], seen["email"], seen["phone"], seen["org"], seen["urls[LinkedIn]"]) == ("Asha Rao", "asha@example.com", "9000000001", "Initech", "https://www.linkedin.com/in/asha"), "not what the site read from the resume"
            assert seen["location"].startswith("Bengaluru") and json.loads(seen["selectedLocation"])["name"].startswith("Bengaluru")
            assert "8.4" in seen["cards[a][field0]"] and "60" in seen["cards[a][field1]"] and seen["cards[a][field3]"] == "2" and seen["resume"].endswith(".pdf")
            assert "cards[b][field0]" not in seen, "a statement is the user's to tick"
        assert len(site.posts) == 1 + refuse, "one application for each press of the user"
        assert kind == "greenhouse" or all('name="cards[a][field3]"' in p and "%PDF" in p for p in site.posts)
        assert ("refused" in stages) == bool(refuse) and stages[0] == "opening"
        known = {f["key"]: f["value"] for f in c.get("/api/memory").json()["facts"]}
        assert (known["linkedin_url"], known["current_ctc"]) == (("https://www.linkedin.com/in/asha-new", "8.4 LPA") if kind == "greenhouse" else ("https://www.linkedin.com/in/asha", "9 LPA")), known
        assert pg.execute("SELECT status FROM applications").fetchone()["status"] == "submitted"
        print(json.dumps({"app": round(time.time() - started, 1), "there": there["seconds"], "asked": asked, "stages": stages}))
    finally:
        for u in users:
            u.kill()
        c.close()
        server.should_exit = True
        thread.join(timeout=15)
        site.server.shutdown()
