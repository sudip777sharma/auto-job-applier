"""Reviewer-owned gates, round 3: cases the implementer had not seen. Do not edit.

    AJA_TEST_DATABASE_URL=postgresql://... pytest -m integration tests/test_review_gates_round3.py

Real Chromium through Playwright MCP started by the launcher. Local, synthetic.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import os
import threading
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.browser.gateway import BrowserGateway, GatewayConfig
from app.browser.mcp_client import connect
from app.llm.grounding import check_grounding
from app.profile.models import CandidateFact, CandidateProfile, FactKey, FactStatus
from app.profile.store import approve_answer
from app.workflow.application_graph import Services, build_application_graph

pytestmark = pytest.mark.integration
MCP_URL = os.environ.get("AJA_MCP_URL", "http://127.0.0.1:8931/mcp")

NAME = '<div><label for=n>Full Name</label><input id=n required></div>'
EMAIL = '<div><label for=e>Email</label><input id=e required></div>'
SENT = "k=(window.k||0)+1;r.textContent='Sent count '+k;return false"
END = '<button>Submit application</button></form><p id=r></p>'
FORM = f'<form onsubmit="{SENT}">'
Q1, Q2 = "Why do you want to join us?", "Describe a conflict you resolved."
# React-select behaviour: options appear after typing, the choice is shown in a
# sibling element, and the input itself goes back to empty.
SELECT = """<div><span>LABEL*</span><div id=box><div id=val>Select...</div>
<input id=c role=combobox aria-expanded=false aria-label="LABEL"></div><div id=menu role=listbox hidden></div></div>
<script>const O=OPTIONS;function pick(o){val.textContent=o;c.value='';menu.hidden=true}
c.addEventListener('input',()=>{const q=c.value.toLowerCase();setTimeout(()=>{menu.innerHTML='';
O.filter(o=>o.toLowerCase().startsWith(q)).forEach(o=>{const d=document.createElement('div');d.role='option';
d.textContent=o;d.onclick=()=>pick(o);menu.append(d)});menu.hidden=!q},DELAY)})</script>"""


def select(label, options, delay=0, attrs=""):
    return SELECT.replace("<input id=c", f"<input id=c {attrs}").replace("LABEL", label).replace("OPTIONS", json.dumps(options)).replace("DELAY", str(delay))


PAGES = {
    "continue_submits": f'{FORM}{NAME}{EMAIL}<button>Continue</button></form><p id=r></p>',
    "nav1": f'<h1>Step 1</h1><form>{NAME}<button type=button onclick="location=\'/nav2\'">Next</button></form>',
    "nav2": f'<h1>Step 2</h1>{FORM}{EMAIL}{END}',
    "opt1": f'<h1>Step 1</h1><form>{NAME}<div><label for=p>Portfolio notes</label><input id=p></div>'
            '<button type=button onclick="location=\'/nav2\'">Next</button></form>',
    "gen1": f'<h1>Step 1</h1><form><div><label for=q>{Q1}</label><textarea id=q required></textarea></div>'
            '<button type=button onclick="location=\'/gen2\'">Next</button></form>',
    "gen2": f'<h1>Step 2</h1>{FORM}<div><label for=q>{Q2}</label><textarea id=q required></textarea></div>{END}',
    "same1": '<h1>Current job</h1><form><div><label for=q>Reason for leaving</label><input id=q required></div>'
             '<button type=button onclick="location=\'/same2\'">Next</button></form>',
    "same2": f'<h1>Previous job</h1>{FORM}<div><label for=q>Reason for leaving</label><input id=q required></div>{END}',
    "heading_section": f'{FORM}{EMAIL}<h3>Emergency contact</h3><div><label for=n>Name</label><input id=n></div>'
                       f'<div><label for=p>Phone number</label><input id=p></div>{END}',
    "user_picks": f'{FORM}{NAME}{select("Do you require visa sponsorship?", ["Yes", "No"], attrs="required")}{END}'
                  "<script>setTimeout(()=>pick('No'),2000)</script>",
    "starred_dropdown": f'{FORM}{NAME}{select("Do you require visa sponsorship?", ["Yes", "No"])}{END}',
    "slow_options": f'{FORM}{NAME}{select("Location", ["Pune", "Patna"], 700)}{END}',
    "footer": f'{FORM}{NAME}{EMAIL}{END}<footer><label for=nl>Newsletter topic</label><input id=nl>'
              '<button>Subscribe</button></footer>',
    "dropdown_swap": f'{FORM}{NAME}{select("Location", ["Pune", "Patna"])}{END}'
                     "<script>const w=setInterval(()=>{if(val.textContent=='Pune'){clearInterval(w);"
                     "setTimeout(()=>{val.textContent='Patna'},2500)}},50)</script>",
}


@pytest.fixture(scope="module")
def site():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = PAGES.get(self.path.strip("/"))
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(("<!doctype html><title>t</title>" + (body or "")).encode())

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


class Flow:
    def __init__(self, client, graph, url):
        self.client, self.graph, self.url = client, graph, url
        self.cfg = {"configurable": {"thread_id": url}, "recursion_limit": 80}
        self.shown, self.result = [], {}

    async def send(self, value):
        self.result = await self.graph.ainvoke(value, self.cfg)
        ask = self.result["__interrupt__"][0].value if "__interrupt__" in self.result else None
        if ask:
            self.shown.append(ask)
        return ask

    async def start(self):
        return await self.send({"task_id": self.url.rsplit("/", 1)[1], "url": self.url})

    async def start_and_move_on(self):
        """Start, and answer "next" when the only question is a Continue seen for the first time (round 4, s2)."""
        ask = await self.start()
        for _ in range(4):
            questions = (ask or {}).get("questions") or []
            if not questions or any(q["outcome"] != "confirm_next" for q in questions):
                break
            ask = await self.send(Command(resume={"answers": {q["ref"]: "next" for q in questions}}))
        return ask

    async def page(self):
        return await self.client.call("browser_snapshot", {})


@pytest.fixture
async def flow(site, tmp_path):
    values = {FactKey.FULL_NAME: "Demo Candidate", FactKey.EMAIL: "candidate@example.com",
              FactKey.PHONE: "+91 90000 00001", FactKey.CURRENT_CITY: "Pune"}
    profile = CandidateProfile.from_facts(
        CandidateFact(key=k, value=v, status=FactStatus.VERIFIED, source="user:synthetic") for k, v in values.items())
    async with connect(MCP_URL) as client:
        async def make(page, conn=None):
            gw = BrowserGateway(client, GatewayConfig(frozenset({"127.0.0.1"}), tmp_path, frozenset({".pdf"}), 10**6))
            await gw.connect()
            graph = build_application_graph(gw, profile, InMemorySaver(), Services(conn=conn))
            return Flow(client, graph, f"{site}/{page}")
        yield make


async def test_r1_a_continue_button_that_submits_is_not_clicked_without_approval(flow):
    f = await flow("continue_submits")
    await f.start()
    assert "Sent count" not in await f.page(), "submitted an application the user never approved"


async def test_r2_final_review_shows_values_typed_on_earlier_steps(flow):
    f = await flow("nav1")
    ask = await f.start_and_move_on()
    assert ask["kind"] == "approve_submit"
    values = [x["value"] for x in ask["filled"]]
    assert "candidate@example.com" in values
    assert "Demo Candidate" in values, "step 1 values vanished from the review"


async def test_r3_fields_left_empty_on_earlier_steps_are_disclosed(flow):
    f = await flow("opt1")
    await f.start_and_move_on()
    assert "Portfolio notes" in json.dumps(f.shown)


async def test_r4_an_answer_for_one_question_never_lands_in_another(flow, pg):
    approve_answer(pg, Q1, "I admire your payments work.", [])
    f = await flow("gen1", conn=pg)
    ask = await f.start_and_move_on()
    assert "I admire your payments work." not in await f.page(), f"step 1's answer was typed into {Q2!r}"
    assert ask["kind"] == "needs_input" and Q2 in json.dumps(ask)


async def test_r5_same_label_on_a_later_step_is_asked_again(flow):
    f = await flow("same1")
    ask = await f.start()
    ask = await f.send(Command(resume={"answers": {ask["questions"][0]["ref"]: "Looking for growth"}}))
    assert ask["kind"] == "needs_input", "the current-job answer was reused for the previous job"


async def test_r6_heading_only_emergency_section_is_not_filled_with_the_candidate(flow):
    f = await flow("heading_section")
    await f.start()
    text = await f.page()
    assert "candidate@example.com" in text
    assert "Demo Candidate" not in text and "90000" not in text


async def test_r7_a_dropdown_the_user_set_in_the_browser_counts_as_answered(flow):
    f = await flow("user_picks")
    ask = await f.start()
    assert ask["kind"] == "needs_input"
    await asyncio.sleep(3)  # the page's timer plays the user picking "No"
    ask = await f.send(Command(resume={"answers": {}, "note": "done in browser"}))
    assert ask is not None and ask["kind"] == "approve_submit"


async def test_r7b_a_star_beside_a_nested_dropdown_marks_it_required(flow):
    """Greenhouse nests the input a few levels below the element that holds the label and asterisk."""
    f = await flow("starred_dropdown")
    ask = await f.start()
    assert ask["kind"] == "needs_input", "a required question was treated as optional"


async def test_r8_dropdown_options_that_load_slowly_are_waited_for(flow):
    f = await flow("slow_options")
    ask = await f.start()
    assert ask["kind"] == "approve_submit", json.dumps(ask["questions"])


async def test_r9_a_footer_field_does_not_hide_the_submit_button(flow):
    f = await flow("footer")
    ask = await f.start()
    assert ask["kind"] == "approve_submit" and ask["submit_label"] == "Submit application"


async def test_r10_approval_covers_custom_dropdown_selections(flow):
    f = await flow("dropdown_swap")
    ask = await f.start()
    assert ask["kind"] == "approve_submit"
    await asyncio.sleep(4)
    await f.send(Command(resume={"approve": True, "nonce": ask["nonce"]}))
    assert "Sent count" not in await f.page()


@pytest.mark.parametrize("question, answer, source", [
    ("Have you worked with Kafka in production?", "I have worked with Kafka in production.",
     "Built REST services in JavaScript at Acme."),
    ("Describe your Python experience.", "I have 5 years of Python experience.",
     "Fixed 5 bugs. Two years of Java. Wrote one Python script."),
])
def test_r11_the_question_is_not_evidence_and_numbers_keep_their_unit(question, answer, source):
    sources = {1: SimpleNamespace(text=source, section="")}
    assert not check_grounding(answer, [{"text": answer, "evidence_ids": [1]}], sources, question=question).ok
