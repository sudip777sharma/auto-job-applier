"""Reviewer-owned gates for the product layer (commit 617fc38). Do not edit.

    AJA_TEST_DATABASE_URL=postgresql://... pytest -m integration tests/test_review_gates_product.py

The browser tests need Playwright MCP started exactly as the launcher starts
it, on the same machine. Everything is local and synthetic.
"""

from __future__ import annotations

import http.server
import json
import os
import threading
import time
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.browser.gateway import BrowserGateway, GatewayConfig
from app.browser.mcp_client import connect
from app.browser.snapshot import parse_tool_response
from app.config import get_settings
from app.core.errors import AgentError
from app.discovery.adapters import GenericAdapter
from app.discovery.service import Pacing, discover
from app.llm.grounding import check_grounding
from app.llm.tasks import JobAnalysis
from app.storage import repository as repo
from app.workflow.application_graph import Services, build_application_graph
from tests.test_api import client  # noqa: F401  (fixture)

pytestmark = pytest.mark.integration
MCP_URL = os.environ.get("AJA_MCP_URL", "http://127.0.0.1:8931/mcp")

JOB = ("<main><h1>Java Developer</h1><p>Acme in Pune needs Java and Spring Boot with two years of experience "
       "building services.</p><form><label for=f>Resume</label><input id=f type=file></form></main>")
# Shape copied from a live Greenhouse posting: a top "Apply" button that only
# scrolls, asterisks outside the accessible name, custom dropdowns, and an
# "Attach" button beside a file input.
GREENHOUSE = """<main><h1>Backend Engineer</h1><button onclick="n.scrollIntoView()">Apply</button>
<form onsubmit="return false"><div><span>First Name*</span><input id=n aria-label="First Name"></div>
<div><span>Last Name*</span><input aria-label="Last Name"></div><div><span>Email*</span><input aria-label="Email"></div>
<div role=group aria-label="Resume/CV"><button type=button onclick="f.click()">Attach</button>
<label for=f>Attach</label><input type=file id=f></div>
<div><span>Why Acme?*</span><textarea aria-label="Why Acme?"></textarea></div>
<div><span>Do you require visa sponsorship?*</span>
<input role=combobox aria-expanded=false aria-label="Do you require visa sponsorship?"></div>
<button>Submit application</button></form></main>"""


@pytest.fixture(scope="module")
def site():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            body = GREENHOUSE if "greenhouse" in self.path else JOB
            self.wfile.write(("<!doctype html><title>t</title>" + body).encode())

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


async def open_gateway(client_, root):
    gw = BrowserGateway(client_, GatewayConfig(frozenset({"127.0.0.1"}), root, frozenset({".pdf"}), 5_000_000))
    await gw.connect()
    return gw


async def test_p1_slow_model_call_does_not_kill_the_browser_session(pg, site, tmp_path):
    """MCP pings every 3 s and drops the session after 5 s of silence."""

    class SlowLlm:
        model, calls = "slow", []

        def complete(self, task, system, user, schema, **kw):
            time.sleep(12)  # Qwen3 4B on a CPU is routinely this slow
            return JobAnalysis(title="Java Developer", company="Acme")

    async with connect(MCP_URL) as c:
        gw = await open_gateway(c, tmp_path)
        report = await discover(gw, pg, SlowLlm(), url=f"{site}/job", pacing=Pacing(0, 0))
        assert report.analyzed
        snap = await gw.snapshot()
        assert "Java Developer" in snap.text_content()


async def test_p2_browser_may_read_the_folder_resumes_are_stored_in(site):
    root = get_settings().upload_root
    root.mkdir(parents=True, exist_ok=True)
    probe = root / "gate-probe.pdf"
    probe.write_bytes(b"%PDF-1.4 synthetic")
    try:
        async with connect(MCP_URL) as c:
            gw = await open_gateway(c, root)
            await gw.navigate(f"{site}/job")
            snap = await gw.snapshot()
            ref = next(n.ref for n in snap.nodes() if n.role == "button" and n.name == "Resume")
            await gw.upload(ref, "Resume", probe)
    finally:
        probe.unlink()


async def test_p3_greenhouse_shaped_form_reaches_an_honest_review(site, tmp_path, profile):
    async with connect(MCP_URL) as c:
        gw = await open_gateway(c, tmp_path)
        graph = build_application_graph(gw, profile, InMemorySaver())
        result = await graph.ainvoke({"task_id": "gh", "url": f"{site}/greenhouse"},
                                     {"configurable": {"thread_id": "gh"}, "recursion_limit": 60})
        ask = result["__interrupt__"][0].value
        shown = json.dumps(ask)
        for label in ("Why Acme", "visa sponsorship", "Resume"):
            assert label in shown, f"user was never told {label!r} is empty"
        if ask["kind"] == "approve_submit":
            assert ask["submit_label"] == "Submit application"


async def test_p4_approving_a_domain_lets_the_same_job_be_retried(pg, site, tmp_path, profile):
    url = f"{site}/job".replace("127.0.0.1", "localhost")
    job = repo.upsert_job(pg, source="ats", source_job_id="1", url=url, company="Acme", title="Java Developer")
    async with connect(MCP_URL) as c:
        gw = await open_gateway(c, tmp_path)

        async def apply(task):
            graph = build_application_graph(gw, profile, InMemorySaver(), Services(conn=pg))
            return await graph.ainvoke({"task_id": task, "url": url, "job_id": job},
                                       {"configurable": {"thread_id": task}, "recursion_limit": 60})

        try:
            await apply("first")
        except AgentError:
            pass
        gw.set_allowed_hosts(frozenset({"127.0.0.1", "localhost"}))
        assert (await apply("second")).get("status") != "duplicate"


def test_p5_api_refuses_other_websites(client):  # noqa: F811
    """Any page open in any browser on the laptop can reach 127.0.0.1:8000."""
    evil = {"Origin": "https://evil.example"}
    upload = client.post("/api/documents", headers=evil, files={"file": ("x.txt", b"I led 500 engineers at Google.")},
                         data={"kind": "resume", "title": "Backend"})
    assert upload.status_code in {400, 401, 403}, "another website can plant a resume"
    rebind = client.get("/api/profile", headers={"Host": "evil.example"})
    assert rebind.status_code in {400, 401, 403, 421}, "DNS rebinding can read the whole profile"


@pytest.mark.parametrize("answer", ["I have 5 years of professional experience.",
                                    "I led a large team and cut costs by half."])
def test_p6_invented_claims_are_rejected(answer):
    source = SimpleNamespace(text="Built REST services in JavaScript at Acme from 2015 to 2018.", section="")
    assert not check_grounding(answer, [{"text": answer, "evidence_ids": [1]}], {1: source}).ok


def test_p7_job_text_naming_cloudflare_is_not_a_human_check():
    snap = parse_tool_response(
        "### Page\n- Page URL: https://x.example/\n- Page Title: t\n### Snapshot\n```yaml\n- main [ref=e1]:\n"
        '  - heading "Platform Engineer" [level=1] [ref=e2]\n'
        "  - paragraph [ref=e3]: You will run Cloudflare and AWS.\n```\n")
    assert GenericAdapter().detect_blocker(snap) is None
