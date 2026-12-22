"""Reviewer-owned acceptance gates for the form workflow, run in a REAL browser.

    pytest -m integration tests/test_review_gates.py

Needs a Playwright MCP server at AJA_MCP_URL (default http://127.0.0.1:8931/mcp)
on the same machine. Pages are served locally by the test itself; nothing here
touches a real site and all candidate data is synthetic.

Rule for the implementing agent: make these pass by changing app/, never by
editing, skipping or loosening this file. If a gate looks wrong, say so in
docs/KNOWN_ISSUES.md and leave it failing until the reviewer changes it.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import os
import threading

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.browser.gateway import BrowserGateway, GatewayConfig
from app.browser.mcp_client import connect
from app.core.errors import AgentError
from app.forms.engine import fill_known_fields
from app.profile.models import CandidateFact, CandidateProfile, FactKey, FactStatus
from app.workflow.application_graph import build_application_graph

pytestmark = pytest.mark.integration
MCP_URL = os.environ.get("AJA_MCP_URL", "http://127.0.0.1:8931/mcp")

NAME = '<label for=n>Full Name</label><input id=n required>'
EMAIL = '<label for=e>Email</label><input id=e required>'
SENT = "k=(window.k||0)+1;r.textContent='Sent count '+k;return false"
END = '<button>Submit application</button></form><p id=r></p>'

PAGES = {
    "plain": f'<form onsubmit="{SENT}">{NAME}{EMAIL}{END}',
    # Text-input combobox (react-select, Greenhouse) ahead of ordinary fields.
    "combo": f'<form onsubmit="{SENT}">{NAME}<label id=l>Location</label>'
             f'<input role=combobox aria-labelledby=l aria-expanded=false>{EMAIL}{END}',
    "steps": f'<form onsubmit="{SENT}"><div id=s1>{NAME}<button type=button '
             f'onclick="s1.hidden=true;s2.hidden=false">Next</button></div><div id=s2 hidden>{EMAIL}'
             f'<button>Submit application</button></div></form><p id=r></p>',
    # Required only by an asterisk in the label, which is how many portals do it.
    "asterisk": f'<form onsubmit="{SENT}">{NAME}<label for=p>Phone*</label><input id=p>'
                f'<label for=f>Resume*</label><input id=f type=file>'
                f'<label for=w>Why do you want this job?*</label><textarea id=w></textarea>{END}',
    "job_swap": f'<h1 id=h>Java Developer at Acme</h1><form onsubmit="{SENT}">{NAME}{END}'
                "<script>setTimeout(()=>{h.textContent='Unpaid Intern at Other Co'},2000)</script>",
    "value_swap": f'<h1>Java Developer at Acme</h1><form onsubmit="{SENT}">{NAME}{END}'
                  "<script>setTimeout(()=>{n.value='Wrong Person'},2000)</script>",
    "frame": '<h1>Careers</h1><iframe src="http://localhost:PORT/plain" width=600 height=300></iframe>',
    "groups": f'<form onsubmit="{SENT}">{EMAIL}<fieldset><legend>Emergency contact</legend>'
              f'<label for=n>Name</label><input id=n><label for=p>Phone number</label><input id=p></fieldset>{END}',
    "rerender": f'<form onsubmit="{SENT}"><div id=x></div>{END}<script>'
                "function R(){x.innerHTML='<label for=q>Favourite framework</label><input id=q required>'}"
                "R();setTimeout(R,2000)</script>",
    "div_submit": f'<form>{NAME}</form><div style="cursor:pointer" onclick="{SENT}">Submit application</div><p id=r></p>',
}


@pytest.fixture(scope="module")
def port():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = PAGES.get(self.path.strip("/").split("?")[0])
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if body:
                html = "<!doctype html><title>t</title>" + body.replace("PORT", str(self.server.server_port))
                self.wfile.write(html.encode())

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()


@pytest.fixture
def candidate():
    values = {FactKey.FULL_NAME: "Demo Candidate", FactKey.EMAIL: "candidate@example.com",
              FactKey.CURRENT_CITY: "Pune"}
    return CandidateProfile.from_facts(
        CandidateFact(key=k, value=v, status=FactStatus.VERIFIED, source="user:synthetic") for k, v in values.items())


class Flow:
    """Drives the workflow and remembers everything the user was shown."""

    def __init__(self, client, profile, url, root, task):
        self.client, self.profile, self.url, self.root = client, profile, url, root
        self.saver, self.shown = InMemorySaver(), []
        self.cfg = {"configurable": {"thread_id": task}, "recursion_limit": 60}
        self.task = task

    async def gateway(self, client=None):
        gw = BrowserGateway(client or self.client, GatewayConfig(
            frozenset({"127.0.0.1"}), self.root, frozenset({".pdf"}), 1_000_000))
        await gw.connect()
        return gw

    async def send(self, value, client=None):
        graph = build_application_graph(await self.gateway(client), self.profile, self.saver)
        result = await graph.ainvoke(value, self.cfg)
        ask = result["__interrupt__"][0].value if "__interrupt__" in result else None
        if ask:
            self.shown.append(ask)
        return ask

    async def start(self):
        return await self.send({"task_id": self.task, "url": self.url})

    async def approve(self, ask, client=None):
        return await self.send(Command(resume={"approve": True, "nonce": ask["nonce"]}), client)

    async def page(self):
        return await self.client.call("browser_snapshot", {})


@pytest.fixture
async def flow(port, candidate, tmp_path):
    async with connect(MCP_URL) as client:
        yield lambda page: Flow(client, candidate, f"http://127.0.0.1:{port}/{page}", tmp_path, page)


async def approve_tolerating_refusal(f, ask):
    try:
        await f.approve(ask)
    except AgentError:
        pass  # refusing loudly is as good as asking again


async def test_control_plain_form_submits_once_after_approval(flow):
    f = flow("plain")
    ask = await f.start()
    assert ask["kind"] == "approve_submit"
    assert "Sent count" not in await f.page()
    await f.approve(ask)
    assert "Sent count 1" in await f.page()


async def test_g1_one_unfillable_widget_does_not_block_the_fields_after_it(flow, candidate):
    f = flow("combo")
    gw = await f.gateway()
    await gw.navigate(f.url)
    await fill_known_fields(gw, candidate)
    assert "candidate@example.com" in await f.page()


async def test_g2_multi_step_form_never_asks_for_approval_without_a_submit_button(flow):
    f = flow("steps")
    ask = await f.start()
    assert ask is not None
    if ask["kind"] == "approve_submit":
        assert ask["submit_label"], "asked the user to approve a submit that cannot happen"
        assert "candidate@example.com" in json.dumps(ask["filled"])


async def test_g3_user_is_told_about_every_empty_field_before_approving(flow):
    f = flow("asterisk")
    await f.start()
    shown = json.dumps(f.shown)
    missing = [label for label in ("Phone", "Resume", "Why do you want this job") if label not in shown]
    assert not missing, f"user could approve without ever seeing these are empty: {missing}"


@pytest.mark.parametrize("page", ["job_swap", "value_swap"])
async def test_g4_approval_is_void_if_the_page_changed_since_review(flow, page):
    f = flow(page)
    ask = await f.start()
    assert ask["kind"] == "approve_submit"
    await asyncio.sleep(3)
    await approve_tolerating_refusal(f, ask)
    assert "Sent count" not in await f.page()


async def test_g5_no_candidate_data_goes_into_a_frame_from_an_unapproved_host(flow):
    f = flow("frame")
    try:
        await f.start()
    except AgentError:
        pass
    assert "candidate@example.com" not in await f.page()


async def test_g6_candidate_details_do_not_go_into_someone_elses_section(flow, candidate):
    f = flow("groups")
    gw = await f.gateway()
    await gw.navigate(f.url)
    await fill_known_fields(gw, candidate)
    text = await f.page()
    assert "candidate@example.com" in text  # the applicant's own field is still filled
    assert "Demo Candidate" not in text


async def test_g7_user_answer_survives_a_re_render(flow):
    f = flow("rerender")
    ask = await f.start()
    ref = next(q["ref"] for q in ask["questions"] if q["label"] == "Favourite framework")
    await asyncio.sleep(3)
    await f.send(Command(resume={"answers": {ref: "Spring"}}))
    assert "Spring" in await f.page()


async def test_g8_crash_after_the_submit_click_does_not_submit_twice(flow):
    f = flow("plain")
    ask = await f.start()

    class DiesAfterSubmit:
        clicked = False

        async def list_tools(self):
            return await f.client.list_tools()

        async def call(self, name, arguments):
            if self.clicked:
                raise ConnectionError("process died")
            out = await f.client.call(name, arguments)
            self.clicked = name == "browser_click"
            return out

    with pytest.raises(Exception):
        await f.approve(ask, DiesAfterSubmit())
    assert "Sent count 1" in await f.page()
    try:
        await f.send(None)  # restart: new gateway, same checkpoint
    except AgentError:
        pass
    assert "Sent count 1" in await f.page()


async def test_g9_plain_click_refuses_a_submit_that_is_not_a_button(flow):
    f = flow("div_submit")
    gw = await f.gateway()
    await gw.navigate(f.url)
    node = next(n for n in (await gw.snapshot()).nodes() if (n.value or n.name) == "Submit application")
    with pytest.raises(AgentError):
        await gw.click(node.ref, "Submit application")
    assert "Sent count" not in await f.page()
