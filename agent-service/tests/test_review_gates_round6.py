"""Reviewer gates, round 6. Written against 17d358e after the first run on a real job site; do not edit, make them pass.

    pytest tests/test_review_gates_round6.py                       # r1, r2, r4 (r1 and r2 need AJA_TEST_DATABASE_URL)
    pytest -m integration tests/test_review_gates_round6.py        # r3 and r5, real Chromium

What happened: the user gave one job link. That job was closed and the site sent the browser to the company's list of
open jobs. The app read other jobs from that list and would have filled the best one. It only stopped because it took
the small reCAPTCHA logo on the next page for a human check. Local synthetic pages only.
"""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from tests.fakes import El, FakePage
from tests.test_autopilot import env, setup_profile, wait_phase  # noqa: F401  (env is a fixture)

HOST = "jobs.board.example"
ASKED = f"https://{HOST}/acme/jobs/111"
BOARD = f"https://{HOST}/acme"
OTHERS = {f"https://{HOST}/acme/jobs/{n}": title for n, title in
          ((222, "Senior Data Scientist"), (333, "Implementation Manager"), (444, "Java Developer"))}


def _links():
    return [El("listitem", "", None, children=[El("link", t, f"e{40 + i}", url=u), El("generic", "Hyderabad", f"e{60 + i}")])
            for i, (u, t) in enumerate(OTHERS.items())]


def _other(url, title):
    return FakePage(url=url, title=f"{title} - Acme", heading=title,
                    texts=["Acme", "Hyderabad", "Required: Java, Spring Boot. 2-4 years."],
                    elements=[El("textbox", "Full Name", "e5", required=True), El("button", "Submit application", "e9")])


def _run(make, env, asked: FakePage):
    """Give Home the link to one job, with filling real sites on, the way the user did."""
    with make(asked) as c:
        setup_profile(c, env)
        c.mcp.pages.update({ASKED: asked, **{u: _other(u, t) for u, t in OTHERS.items()}})
        c.app.state.autopilot.rt.settings.fill_real_sites = True  # one run on a real site
        c.post("/api/domains", json={"host": HOST, "status": "approved"})
        assert c.post("/api/auto/start", json={"url": ASKED}).status_code == 200
        state = wait_phase(c, "ask", "review", "scored", "failed", "done", timeout=120)  # the app paces itself between job pages
        jobs = [r["url"] for r in env[3].execute("SELECT url FROM jobs").fetchall()]
        opened = [a["url"] for n, a in c.mcp.calls if n == "browser_navigate"]
        filled = [n for n, _ in c.mcp.calls if n in {"browser_fill_form", "browser_type", "browser_file_upload"}]
    return state, jobs, opened, filled


# --------------------------------------------------------------------------- r1: one link means that one job


def test_r1_a_closed_job_that_leads_to_a_list_stops_and_says_so(env):
    board = FakePage(url=f"{BOARD}?error=true", title="Jobs at Acme", heading="Current openings at Acme",
                     texts=["The job you are looking for is no longer open."], elements=_links())
    state, jobs, opened, filled = _run(env[0], env, board)
    assert opened == [ASKED], f"opened jobs the user didn't give: {opened[1:]}"
    assert jobs == [], f"saved jobs the user didn't give: {jobs}"
    assert not filled
    assert state["phase"] == "failed" and state["job"] is None
    assert "closed" in state["message"].lower() or "no longer open" in state["message"].lower(), state["message"]


def test_r2_an_open_job_page_with_other_openings_on_it_reads_only_that_job(env):
    page = _other(ASKED, "Associate Software Engineer")
    page.elements = [*page.elements, *_links()]
    state, jobs, opened, _ = _run(env[0], env, page)
    assert opened and set(opened) == {ASKED}, f"opened jobs the user didn't give: {sorted(set(opened) - {ASKED})}"
    assert jobs == [ASKED], jobs
    assert state["phase"] in {"ask", "review"}, state["message"]


# --------------------------------------------------------------------------- r4: the job facts must fit in the reply


def _longest(schema: dict, defs: dict) -> int:
    """The most characters a reply that follows this schema can hold. Unbounded text fails."""
    if ref := schema.get("$ref"):
        return _longest(defs[ref.rsplit("/", 1)[-1]], defs)
    if options := schema.get("anyOf") or schema.get("allOf"):
        return max(_longest(o, defs) for o in options)
    if "enum" in schema or "const" in schema:
        return max(len(str(v)) + 2 for v in schema.get("enum", [schema.get("const")]))
    kind = schema.get("type")
    if kind == "string":
        assert "maxLength" in schema, f"text with no limit: {schema}"
        return schema["maxLength"] + 2
    if kind == "array":
        assert "maxItems" in schema, f"list with no limit: {schema}"
        return schema["maxItems"] * (_longest(schema["items"], defs) + 2) + 2
    if kind == "object":
        return sum(len(k) + 6 + _longest(v, defs) for k, v in schema["properties"].items()) + 2
    return 6


def test_r4_what_the_job_facts_schema_allows_fits_in_the_reply():
    """qwen3:4b copied whole sentences as skills, ran out of its 600 tokens, and the reply was cut off. It took 88 s,
    and the second try, with the same limits, took another 90 s and was cut off at the same place."""
    from app.llm import tasks
    from app.llm.client import ScriptedLlm

    seen = {}

    class Spy(ScriptedLlm):
        def complete(self, task, system, user, schema, *, think=False, max_tokens=512):
            seen.update(schema=schema.model_json_schema(), tokens=max_tokens)
            return super().complete(task, system, user, schema, think=think, max_tokens=max_tokens)

    tasks.analyze_job(Spy({"analyze_job": [json.dumps({"title": "Engineer"})]}), "Engineer. Java.")
    longest = _longest(seen["schema"], seen["schema"].get("$defs", {}))
    assert longest / 3 <= seen["tokens"], f"up to {longest} characters allowed, {seen['tokens']} tokens given"


# --------------------------------------------------------------------------- r3: a logo is not a human check

_ANCHOR_INVISIBLE = ("<!doctype html><title>reCAPTCHA</title><div><span>protected by <strong>reCAPTCHA</strong></span>"
                     "<div><a href=https://www.google.com/intl/en/policies/privacy/>Privacy</a> - "
                     "<a href=https://www.google.com/intl/en/policies/terms/>Terms</a></div></div>")
_ANCHOR_BOX = ("<!doctype html><title>reCAPTCHA</title><span role=checkbox aria-checked=false tabindex=0 "
               "aria-labelledby=l style='display:inline-block;width:20px;height:20px'></span>"
               "<label id=l>I'm not a robot</label>")
_BFRAME = ("<!doctype html><title>reCAPTCHA</title><div>Select all images with <strong>buses</strong></div>"
           "<button>Verify</button>")
_BADGE = ("<div class=grecaptcha-badge data-style=bottomright style='width:256px;height:60px;position:fixed;"
          "right:-186px;bottom:14px'><iframe title=reCAPTCHA width=256 height=60 name=a-x1 "
          "src='/recaptcha/enterprise/anchor?ar=1&k=test&size=invisible'></iframe></div>")
_WAITING = ("<div style='visibility:{v};position:absolute;top:{y}px;left:0'><iframe style='width:300px;height:300px' "
            "title='recaptcha challenge expires in two minutes' name=c-x1 src='/recaptcha/enterprise/bframe?k=test'></iframe></div>")
_JOB = ("<!doctype html><title>Job Application for Engineer at Acme</title><main><h1>Engineer</h1><p>Hyderabad</p>"
        "<p>Required: Java, Spring Boot. We build payment services for banks.</p><form><label for=n>Full Name</label>"
        "<input id=n required>{extra}<button type=button>Submit application</button></form></main>{end}")
PAGES = {
    "/badge": _JOB.format(extra="", end=_BADGE + _WAITING.format(v="hidden", y=-10000)),
    "/box": _JOB.format(extra="<iframe title=reCAPTCHA width=304 height=78 src='/recaptcha/api2/anchor?ar=1&k=test&size=normal'>"
                              "</iframe>", end=""),
    "/challenge": _JOB.format(extra="", end=_BADGE + _WAITING.format(v="visible", y=10)),
}


@pytest.fixture(scope="module")
def site():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path, _, query = self.path.partition("?")
            body = PAGES.get(path)
            if path.endswith("/anchor"):
                body = _ANCHOR_INVISIBLE if "size=invisible" in query else _ANCHOR_BOX
            elif path.endswith("/bframe"):
                body = _BFRAME
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write((body or "").encode())

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.mark.integration
@pytest.mark.parametrize("path, stops", [("/badge", False), ("/box", True), ("/challenge", True)])
async def test_r3_only_a_check_the_user_must_do_stops_the_run(site, tmp_path, path, stops):
    """"/badge" is a page with the reCAPTCHA logo in the corner: nothing asks the user anything.
    "/box" has the "I'm not a robot" box and "/challenge" an open picture challenge: both are the user's to do."""
    from app.browser.gateway import BrowserGateway, GatewayConfig
    from app.browser.mcp_client import connect
    from app.discovery.adapters import GenericAdapter

    async with connect(os.environ.get("AJA_MCP_URL", "http://127.0.0.1:8931/mcp")) as client:
        gateway = BrowserGateway(client, GatewayConfig(frozenset({"127.0.0.1"}), tmp_path, frozenset({".pdf"}), 10**6))
        await gateway.connect()
        await gateway.navigate(site + path)
        time.sleep(0.5)
        snap = await gateway.snapshot()
        blocker = GenericAdapter().detect_blocker(snap)
    assert bool(blocker) is stops, f"{blocker}\n{snap.raw}"


# --------------------------------------------------------------------------- r5: sites can tell the browser is automated


@pytest.mark.integration
async def test_r5_the_browser_does_not_hide_that_it_is_automated(tmp_path):
    """Playwright MCP adds --disable-blink-features=AutomationControlled unless an argument with that name is already
    set. It makes navigator.webdriver false, which hides the automation from the site. The user's rule is never to get
    around anti-bot controls, so start the browser without it."""
    from app.browser.mcp_client import connect
    from app.config import get_settings
    from app.launcher import mcp_command

    s = get_settings().model_copy(update={"mcp_port": 8957, "browser_profile_dir": tmp_path / "profile",
                                          "screenshot_dir": tmp_path / "shots"})
    for folder in (s.browser_profile_dir, s.screenshot_dir):
        folder.mkdir(parents=True)
    npx = os.environ.get("AJA_TEST_NPX", "npx.cmd" if sys.platform == "win32" else "npx")
    cmd = mcp_command(s, npx) + os.environ.get("AJA_TEST_MCP_ARGS", "").split()
    proc = subprocess.Popen(cmd, cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        reply = None
        for _ in range(40):
            time.sleep(1)
            try:
                async with connect(f"http://127.0.0.1:{s.mcp_port}/mcp") as client:
                    reply = await client.call("browser_evaluate", {"function": "() => 'webdriver=' + navigator.webdriver"})
                break
            except Exception:  # still starting
                continue
        assert reply and "webdriver=true" in reply, reply
    finally:
        proc.terminate()
        proc.wait(10)


# --------------------------------------------------------------------------- r6 to r9: a form built like the big job sites'
#
# Dropdowns are a text box that opens a list (react-select), the file input is invisible behind an "Attach" button and
# is replaced by the file's name once a file is chosen, and there is a second upload box for a cover letter.

_FORM = """<!doctype html><title>Job Application for Engineer at Acme</title><style>
.vh{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0);padding:0;margin:-1px;border:0}
.menu{border:1px solid #999;background:#fff}.box{border:1px solid #999;padding:4px;min-height:24px}.box input{border:0;width:60px}
</style><main><h1>Engineer</h1><button type=button>Apply</button><form id=f onsubmit="return false">
<label for=n>Full Name</label><input id=n required>
<fieldset><legend class=vh>Phone</legend><div class=pick data-id=country data-label="Country" data-short=1
 data-options="India +91|Indonesia +62|British Indian Ocean Territory +246|United States +1"></div>
<label for=p>Phone</label><input id=p type=tel required></fieldset>
<div class=pick data-id=city data-label="Location (City)" data-wait=400
 data-options="Hyderabad, Telangana, India|Pune, Maharashtra, India|Rourkela, Odisha, India"></div>
<div class=up role=group aria-labelledby=u1 data-id=resume><div id=u1>Resume/CV</div></div>
<div class=up role=group aria-labelledby=u2 data-id=cover><div id=u2>Cover Letter</div></div>
<div class=pick data-id=notice data-label="What is your notice period?" data-options="Immediate|30 days|60 days|90 days"></div>
<div class=pick data-id=hear data-label="How did you hear about us?" data-options="LinkedIn|Company website|Referral|Other"></div>
<button type=submit>Submit application</button></form></main><script>
window.got = {};
for (const box of document.querySelectorAll('.pick')) {
  const {id, label, options, short, wait} = box.dataset, all = options.split('|');
  box.innerHTML = `<label id=${id}-l for=${id}>${label}*</label><div class=box><span class=shown></span><input id=${id} role=combobox
    aria-autocomplete=list aria-expanded=false aria-haspopup=true aria-labelledby=${id}-l autocomplete=off></div>`;
  const input = box.querySelector('input'), shown = box.querySelector('.shown'); let menu;
  const close = () => { menu && menu.remove(); menu = null; input.setAttribute('aria-expanded', false); };
  const open = () => { close(); menu = document.createElement('div'); menu.className = 'menu'; menu.setAttribute('role', 'listbox');
    const m = menu; const fill = () => { for (const o of all.filter((o) => o.toLowerCase().includes(input.value.toLowerCase()))) {
      const d = document.createElement('div'); d.setAttribute('role', 'option'); d.tabIndex = -1; d.textContent = o;
      d.onmousedown = (e) => e.preventDefault();
      d.onclick = () => { got[id] = o; shown.textContent = short ? o.split(' ').pop() : o; input.value = ''; close(); }; m.append(d); } };
    wait ? setTimeout(fill, +wait) : fill(); box.append(menu); input.setAttribute('aria-expanded', true); };
  input.onclick = open; input.oninput = open; input.onblur = () => { input.value = ''; close(); };
}
for (const box of document.querySelectorAll('.up')) {
  const id = box.dataset.id, holder = document.createElement('div'); box.append(holder);
  holder.innerHTML = `<button type=button>Attach</button><label class=vh for=${id}>Attach</label>
    <input class=vh type=file id=${id} accept=".pdf,.doc,.docx"> <button type=button>Dropbox</button>`;
  const input = holder.querySelector('input'); holder.querySelector('button').onclick = () => input.click();
  input.onchange = () => { got[id] = input.files[0].name; holder.innerHTML = `<p>${input.files[0].name}</p><button type=button aria-label="Remove file">x</button>`; };
}</script>"""
PAGES["/form"] = _FORM


@pytest.fixture
async def form(site):
    """Start the form with these facts known; returns what the app asks or shows, and what the page holds."""
    import uuid

    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import Command

    from app.browser.gateway import BrowserGateway, GatewayConfig
    from app.browser.mcp_client import connect
    from app.config import get_settings
    from app.profile.models import CandidateFact, CandidateProfile, FactKey, FactStatus
    from app.workflow.application_graph import Services, build_application_graph

    uploads = get_settings().upload_root
    uploads.mkdir(parents=True, exist_ok=True)
    resume = uploads / f"gate-{uuid.uuid4().hex}.pdf"
    resume.write_bytes(b"%PDF-1.4\n%synthetic\n")
    facts = {FactKey.FULL_NAME: "Demo Candidate", FactKey.PHONE: "9000000001", FactKey.CURRENT_CITY: "Pune",
             FactKey.NOTICE_PERIOD_DAYS: 60}
    profile = CandidateProfile.from_facts([CandidateFact(key=k, value=v, status=FactStatus.VERIFIED, source="user:synthetic")
                                           for k, v in facts.items()])
    async with connect(os.environ.get("AJA_MCP_URL", "http://127.0.0.1:8931/mcp")) as client:
        gateway = BrowserGateway(client, GatewayConfig(frozenset({"127.0.0.1"}), uploads, frozenset({".pdf"}), 10**6))
        await gateway.connect()
        graph = build_application_graph(gateway, profile, InMemorySaver(), Services())
        cfg = {"configurable": {"thread_id": uuid.uuid4().hex}, "recursion_limit": 80}

        async def step(payload=None):
            start = {"task_id": cfg["configurable"]["thread_id"], "url": f"{site}/form", "resume_path": str(resume),
                     "resume_label": "Main resume", "resume_filename": "Demo.pdf"}
            result = await graph.ainvoke(start if payload is None else Command(resume=payload), cfg)
            ask = result["__interrupt__"][0].value if "__interrupt__" in result else result
            page = await client.call("browser_evaluate", {"function": "() => 'GOT' + JSON.stringify(window.got) + 'END'"})
            return ask, json.loads(page.split("GOT", 1)[1].split("END", 1)[0].replace('\\"', '"'))

        yield step
    resume.unlink(missing_ok=True)


def _asked(ask):
    return {q["label"].rstrip("*"): q for q in ask.get("questions", [])}


@pytest.mark.integration
async def test_r6_the_resume_goes_in_the_resume_box_and_nowhere_else(form):
    """Was: "several file upload fields; tell me which one takes the resume", with nothing on Home to answer it. Once the
    box is known, clicking the invisible input timed out and ended the run, and the cover letter box is the only one left
    after the resume is attached."""
    ask, got = await form()
    assert got.get("resume") == "Demo.pdf", _asked(ask)
    assert "cover" not in got
    ask, got = await form({"answers": {q["ref"]: {"Country": "India"}.get(label, "LinkedIn") for label, q in _asked(ask).items()}})
    assert ask.get("kind") == "approve_submit", [q["reason"] for q in ask.get("questions", [])]
    assert ask["resume"]["file"] == "Demo.pdf", "the review must name the file the page shows"
    assert "cover" not in got


@pytest.mark.integration
async def test_r7_what_the_profile_knows_is_not_asked(form):
    """Phone sits in a group called "Phone"; the others are the same facts in other words."""
    ask, got = await form()
    asked = _asked(ask)
    assert not {"Phone", "Location (City)", "What is your notice period?"} & set(asked), sorted(asked)
    assert got.get("city") == "Pune, Maharashtra, India" and got.get("notice") == "60 days", got


@pytest.mark.integration
async def test_r8_a_country_box_that_shows_only_the_dial_code_is_accepted(form):
    ask, _ = await form()
    ask, got = await form({"answers": {q["ref"]: {"Country": "India"}.get(label, "LinkedIn") for label, q in _asked(ask).items()}})
    assert got.get("country") == "India +91"
    assert "Country" not in _asked(ask), _asked(ask)["Country"]["reason"]


@pytest.mark.integration
async def test_r9_a_dropdown_question_shows_its_choices(form):
    """The user had to guess what the list on the page says. Open the list, read it, close it, and show the choices."""
    ask, _ = await form()
    assert list(_asked(ask)["How did you hear about us?"]["options"]) == ["LinkedIn", "Company website", "Referral", "Other"]


def test_r10_a_dropdown_answer_can_be_remembered():
    """"How did you hear about us?" as a text box is remembered; the same question as a dropdown is asked every time."""
    from app.autopilot.memory import memory_for

    for label in ("How did you hear about us?", "Are you at least 18 years of age?", "Country"):
        assert memory_for({"ref": "e1", "role": "combobox", "label": label, "outcome": "needs_user"}), label
    # Never the ones that are the user's to give each time.
    for label in ("I consent to a background check", "Gender"):
        assert memory_for({"ref": "e1", "role": "combobox", "label": label, "outcome": "user_only"}) is None, label
