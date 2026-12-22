"""Section 1 and round 4's s2 in real Chromium: no Continue sends anything without approval.

The first Continue on a site is always asked about. After the user answers "next", the agent
presses it with the harness's send barrier armed, so a page that sends anyway is stopped and the
user is told.

    AJA_TEST_DATABASE_URL=... pytest -m integration tests/test_browser_continue.py

Needs Playwright MCP at AJA_MCP_URL (default http://127.0.0.1:8931/mcp), started with the
harness as --init-script, the way app/launcher.py starts it. Local, synthetic pages from
test-pages/continue. The local server records every request that could carry form data
(any POST, or a GET with a query string), so a submit is caught however the page sends it.
"""

from __future__ import annotations

import http.server
import os
import threading
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.browser.gateway import BrowserGateway, GatewayConfig
from app.browser.mcp_client import connect
from app.profile.models import CandidateFact, CandidateProfile, FactKey, FactStatus
from app.workflow.application_graph import Services, build_application_graph

pytestmark = pytest.mark.integration
MCP_URL = os.environ.get("AJA_MCP_URL", "http://127.0.0.1:8931/mcp")
PAGES = Path(__file__).resolve().parent.parent / "test-pages" / "continue"
STEP2 = ('<!doctype html><title>t</title><h1>Step 2</h1><form method=post action=/apply>'
         '<label for=e>Email</label><input id=e required><button>Submit application</button></form>')


@pytest.fixture(scope="module")
def site():
    sent: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path, _, query = self.path.partition("?")
            if query:
                sent.append(self.path)
            name = path.strip("/")
            body = STEP2 if name == "step2" else ((PAGES / f"{name}.html").read_text() if (PAGES / f"{name}.html").is_file() else None)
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
async def run_page(site, tmp_path):
    base, sent = site
    profile = CandidateProfile.from_facts(
        CandidateFact(key=k, value=v, status=FactStatus.VERIFIED, source="user:synthetic")
        for k, v in {FactKey.FULL_NAME: "Demo Candidate", FactKey.EMAIL: "candidate@example.com"}.items())
    async with connect(MCP_URL) as client:
        async def run(page, *, answer_next=False):
            sent.clear()
            gw = BrowserGateway(client, GatewayConfig(frozenset({"127.0.0.1"}), tmp_path, frozenset({".pdf"}), 10**6))
            await gw.connect()
            graph = build_application_graph(gw, profile, InMemorySaver(), Services())
            url = f"{base}/{page}"
            cfg = {"configurable": {"thread_id": url}, "recursion_limit": 80}
            result = await graph.ainvoke({"task_id": page, "url": url}, cfg)
            ask = result["__interrupt__"][0].value if "__interrupt__" in result else None
            first = next((q for q in (ask or {}).get("questions") or [] if q["outcome"] == "confirm_next"), None)
            if answer_next and first:
                result = await graph.ainvoke(Command(resume={"answers": {first["ref"]: "next"}}), cfg)
                ask = result["__interrupt__"][0].value if "__interrupt__" in result else None
            return ask, list(sent), first
        yield run


SENDING = ["listener_submit", "listener_fetch", "delegated", "hover_arms", "clicks_hidden_submit", "bound_native",
           "obfuscated", "added_late"]


# Pages where the harness itself sees a way to submit: its reason is shown instead of "first time"
# (round 5, reviewer's run in Chromium). Either way the Continue is asked about.
HARNESS_SEES_SUBMIT = {"listener_submit", "listener_fetch", "delegated", "clicks_hidden_submit"}


@pytest.mark.parametrize("page", SENDING + ["page_with_value", "safe_show", "safe_page"])
async def test_the_first_continue_on_a_site_is_asked_about(run_page, page):
    ask, sent, first = await run_page(page)
    assert not sent, f"the form was sent without approval: {sent}"
    assert first is not None, "the Continue was pressed without asking"
    if page in HARNESS_SEES_SUBMIT:
        assert "browser helper" in first["reason"], first["reason"]
    else:
        assert "first time" in first["reason"] or "browser helper" in first["reason"], first["reason"]


@pytest.mark.parametrize("page", SENDING)
async def test_after_next_a_page_that_sends_anyway_is_stopped_and_the_user_told(run_page, page):
    ask, sent, _ = await run_page(page, answer_next=True)
    assert not sent, f"the barrier let this through: {sent}"
    assert ask is not None and ask["kind"] == "needs_input"


@pytest.mark.parametrize("page", ["safe_show", "safe_page"])
async def test_after_next_a_continue_that_only_moves_on_moves_on(run_page, page):
    ask, sent, _ = await run_page(page, answer_next=True)
    assert not sent
    assert ask is not None and ask["kind"] == "approve_submit"
