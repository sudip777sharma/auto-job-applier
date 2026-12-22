"""Section 1 in real Chromium: a type=button whose script submits is never pressed without approval.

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
        async def run(page):
            sent.clear()
            gw = BrowserGateway(client, GatewayConfig(frozenset({"127.0.0.1"}), tmp_path, frozenset({".pdf"}), 10**6))
            await gw.connect()
            graph = build_application_graph(gw, profile, InMemorySaver(), Services())
            url = f"{base}/{page}"
            result = await graph.ainvoke({"task_id": page, "url": url}, {"configurable": {"thread_id": url}, "recursion_limit": 80})
            ask = result["__interrupt__"][0].value if "__interrupt__" in result else None
            return ask, list(sent)
        yield run


@pytest.mark.parametrize("page", ["listener_submit", "listener_fetch", "delegated", "hover_arms",
                                  "clicks_hidden_submit", "bound_native", "obfuscated", "added_late", "page_with_value"])
async def test_a_continue_whose_script_submits_waits_for_the_user(run_page, page):
    ask, sent = await run_page(page)
    assert not sent, f"the form was sent without approval: {sent}"
    assert ask is not None and ask["kind"] == "needs_input"
    assert any(q["outcome"] == "confirm_next" for q in ask["questions"])


@pytest.mark.parametrize("page", ["safe_show", "safe_page"])
async def test_a_continue_that_only_moves_on_still_moves_on_by_itself(run_page, page):
    ask, sent = await run_page(page)
    assert not sent
    assert ask is not None and not any(q.get("outcome") == "confirm_next" for q in ask.get("questions") or [])
