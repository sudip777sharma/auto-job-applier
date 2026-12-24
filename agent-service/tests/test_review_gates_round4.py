"""Reviewer gates, round 4. Written against 325f7a3; do not edit, make them pass.

    pytest tests/test_review_gates_round4.py                       # s1, no browser
    pytest -m integration tests/test_review_gates_round4.py        # s2 to s5, real Chromium

The browser tests need Playwright MCP at AJA_MCP_URL, started the way app/launcher.py starts it
(harness as --init-script, working directory = settings.upload_root). Local synthetic pages only.
"""

from __future__ import annotations

import ast
import http.server
import os
import subprocess
import threading
import uuid
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

ROOT = Path(__file__).resolve().parent.parent
MCP_URL = os.environ.get("AJA_MCP_URL", "http://127.0.0.1:8931/mcp")


# --------------------------------------------------------------------------- s1: the repository is complete


def test_s1_every_module_the_app_imports_is_committed():
    """.gitignore hid app/llm/resume_answers.py ("**/*resume*"), so a fresh clone could not start."""
    tracked = set(subprocess.run(["git", "ls-files", "app", "tests"], cwd=ROOT, capture_output=True, text=True,
                                 check=True).stdout.splitlines())
    missing = set()
    for name in sorted(n for n in tracked if n.endswith(".py")):
        for node in ast.walk(ast.parse((ROOT / name).read_text(encoding="utf-8-sig"))):
            modules = []
            if isinstance(node, ast.Import):
                modules = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                modules = [node.module]
            for module in modules:
                if module.split(".")[0] not in {"app", "tests"}:
                    continue
                path = module.replace(".", "/")
                if f"{path}.py" not in tracked and not any(t.startswith(f"{path}/") for t in tracked):
                    missing.add(f"{module} (imported by {name})")
    assert not missing, f"imported but not in Git: {sorted(missing)}"


# --------------------------------------------------------------------------- browser fixtures

_CONTINUE = ('<!doctype html><title>t</title><form id=f method=post action=/apply><label for=n>Full Name</label>'
             '<input id=n required><button type=button id=c {attrs}>Continue</button>{inside}</form>{after}')


def _page(attrs="", inside="", after=""):
    return _CONTINUE.format(attrs=attrs, inside=inside, after=after)


SENDING = {
    # A button without a type is a submit button, and the browser reads the type after the click handler ran.
    "type_removed": _page(attrs="onclick=\"c.removeAttribute('type')\""),
    "type_removed_by_listener": _page(after="<script>c.addEventListener('click',()=>{c.removeAttribute('type')})</script>"),
    "focus_runs_a_submit": _page(attrs='onclick="z.focus()"', inside="<input id=z aria-hidden=true tabindex=-1>",
                                 after="<script>z.onfocus=()=>f.submit()</script>"),
    "observer_submits": _page(attrs='onclick="s.hidden=false"', inside="<div id=s hidden>x</div>",
                              after="<script>new MutationObserver(()=>f.submit()).observe(s,{attributes:true})</script>"),
    "transition_submits": _page(attrs="onclick=\"s.className='on'\"",
                                inside="<div id=s style='width:1px;height:1px;opacity:0;transition:opacity .05s'></div>"
                                       "<style>.on{opacity:1!important}</style>",
                                after="<script>s.addEventListener('transitionend',()=>f.submit())</script>"),
    "toggle_submits": _page(attrs='onclick="d.open=true"', inside="<details id=d><summary>m</summary>x</details>",
                            after="<script>d.addEventListener('toggle',()=>f.submit())</script>"),
}
FORMS = {
    "resume": '<!doctype html><title>t</title><h1>Engineer</h1><form id=f onsubmit="return false">'
              "<label for=n>Full Name</label><input id=n required><label for=r>Resume</label><input type=file id=r>"
              "<button>Submit application</button></form>",
    "notice": '<!doctype html><title>t</title><h1>Engineer</h1><form id=f onsubmit="return false">'
              "<label for=n>Full Name</label><input id=n required>"
              "<label for=d>Notice Period (in days)</label><input id=d type=number required>"
              "<button>Submit application</button></form>",
    "consent": '<!doctype html><title>t</title><h1>Engineer</h1><form id=f onsubmit="return false">'
               "<label for=n>Full Name</label><input id=n required>"
               "<label for=d>Notice Period (in days)</label><input id=d type=number required>"
               "<label><input type=checkbox id=k required> I agree to the privacy notice</label>"
               "<button>Submit application</button></form>",
}


@pytest.fixture(scope="module")
def site():
    sent: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path, _, query = self.path.partition("?")
            if query:
                sent.append(self.path)
            body = {**SENDING, **FORMS}.get(path.strip("/"))
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write((body or "").encode())

        def do_POST(self):
            sent.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<p>Thank you for applying</p>")

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", sent
    server.shutdown()


@pytest.fixture
async def flow(site):
    from app.browser.gateway import BrowserGateway, GatewayConfig
    from app.browser.mcp_client import connect
    from app.config import get_settings
    from app.profile.models import CandidateFact, CandidateProfile, FactKey, FactStatus
    from app.workflow.application_graph import Services, build_application_graph

    base, sent = site
    sent.clear()
    uploads = get_settings().upload_root
    uploads.mkdir(parents=True, exist_ok=True)
    profile = CandidateProfile.from_facts([CandidateFact(key=FactKey.FULL_NAME, value="Demo Candidate",
                                                         status=FactStatus.VERIFIED, source="user:synthetic")])
    async with connect(MCP_URL) as client:
        gateway = BrowserGateway(client, GatewayConfig(frozenset({"127.0.0.1"}), uploads, frozenset({".pdf"}), 10**6))
        await gateway.connect()

        class Flow:
            def __init__(self):
                self.gateway, self.client, self.sent, self.uploads = gateway, client, sent, uploads
                self.graph = build_application_graph(gateway, profile, InMemorySaver(), Services())
                self.cfg = {"configurable": {"thread_id": uuid.uuid4().hex}, "recursion_limit": 80}

            async def start(self, page, **state):
                return self._ask(await self.graph.ainvoke(
                    {"task_id": self.cfg["configurable"]["thread_id"], "url": f"{base}/{page}", **state}, self.cfg))

            async def reply(self, payload):
                return self._ask(await self.graph.ainvoke(Command(resume=payload), self.cfg))

            @staticmethod
            def _ask(result):
                return result["__interrupt__"][0].value if "__interrupt__" in result else result

            async def lose_the_page(self):
                """What an app restart does: the agent browser comes back on a blank page."""
                await self.client.call("browser_navigate", {"url": "about:blank"})

        yield Flow()


# --------------------------------------------------------------------------- s2: Continue


@pytest.mark.integration
@pytest.mark.parametrize("page", list(SENDING))
async def test_s2_nothing_is_sent_by_continue_without_approval(flow, page):
    ask = await flow.start(page)
    assert not flow.sent, f"sent without approval: {flow.sent}"
    assert ask.get("kind") == "needs_input"


# --------------------------------------------------------------------------- s3: resume after a restart


@pytest.mark.integration
async def test_s3_the_resume_is_attached_again_after_a_restart(flow):
    from app.browser.gateway import attached_files

    resume = flow.uploads / f"gate-{uuid.uuid4().hex}.pdf"
    resume.write_bytes(b"%PDF-1.4\n%synthetic\n")
    try:
        ask = await flow.start("resume", resume_path=str(resume), resume_label="Main resume", resume_filename="Demo.pdf")
        assert ask["kind"] == "approve_submit" and attached_files(await flow.gateway.console())
        await flow.lose_the_page()
        ask = await flow.reply({"approve": True, "nonce": ask["nonce"]})
        assert ask.get("kind") == "approve_submit", "the user must review the reopened form"
        assert attached_files(await flow.gateway.console()), "the review names a resume, but the page has no file"
    finally:
        resume.unlink(missing_ok=True)


# --------------------------------------------------------------------------- s4: a number box


@pytest.mark.integration
@pytest.mark.parametrize("typed", ["60 days", "60"])
async def test_s4_a_number_with_a_unit_is_understood(flow, typed):
    ask = await flow.start("notice")
    ref = next(q["ref"] for q in ask["questions"] if q["label"].startswith("Notice"))
    ask = await flow.reply({"answers": {ref: typed}})
    assert ask.get("kind") == "approve_submit", [q["reason"][:160] for q in ask.get("questions", [])]
    assert next(f["value"] for f in ask["filled"] if f["label"].startswith("Notice")) == "60"


# --------------------------------------------------------------------------- s5: progress is not being stuck


@pytest.mark.integration
async def test_s5_a_run_that_keeps_moving_is_not_given_up(flow):
    """Fill rounds are counted over the whole run, so edits and a restart use them up and the next
    question ends the application as "stuck". Only rounds that change nothing should count."""
    async def tick():
        box = next(f for f in (await flow.gateway.snapshot()).form_fields() if f.role == "checkbox")
        await flow.client.call("browser_click", {"element": "consent", "ref": box.ref, "target": box.ref})

    ask = await flow.start("consent")
    ref = next(q["ref"] for q in ask["questions"] if q["label"].startswith("Notice"))
    await tick()  # only the user may tick it, in the agent browser
    for days in ("30", "45", "60"):  # the answer, then two changes from the review screen
        ask = await flow.reply({"answers": {ref: days}})
        assert ask.get("kind") == "approve_submit", ask.get("status")
    await flow.lose_the_page()
    ask = await flow.reply({"approve": True, "nonce": ask["nonce"]})
    # The tick went with the page. Since 24 December a consent waits on the review instead of being asked for before it.
    assert ask.get("kind") == "approve_submit", f"gave up with status {ask.get('status')!r} instead of showing the review again"
    assert [a["done"] for a in ask["agree"]] == [False] and not flow.sent
    ask = await flow.reply({"approve": True, "nonce": ask["nonce"]})
    box = next(f for f in (await flow.gateway.snapshot()).form_fields() if f.role == "checkbox")
    assert box.checked is True, "ticked after the press"
    assert [q["key"] for q in ask["questions"]] == ["after_send"], "pressed; this page goes nowhere, so the user says whether it went through"
