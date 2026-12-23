"""Forms laid out like real Lever and Ashby forms, looked at on 24 December 2026 (tests/layouts, test-pages/boards).

    pytest tests/test_board_layouts.py                       # reading the layouts
    pytest -m integration tests/test_board_layouts.py        # filling local copies in real Chromium

The companies, names and answers are made up.
"""

from __future__ import annotations

import http.server
import json
import os
import threading
from functools import partial
from pathlib import Path

import pytest

from app.browser.gateway import still_loading
from app.browser.snapshot import parse_tool_response
from app.forms.answers import radio_groups
from app.forms.classifier import FieldKind, classify
from app.profile.models import FactKey

HERE = Path(__file__).parent
PAGES = HERE.parent / "test-pages" / "boards"


def layout(name):
    text = (HERE / "layouts" / f"{name}.yaml").read_text(encoding="utf-8")
    snap = parse_tool_response(f"### Page\n- Page URL: https://jobs.acme.example/1/apply\n- Page Title: Acme\n### Snapshot\n```yaml\n{text}\n```\n")
    return snap, {f.ref: f for f in snap.form_fields()}


def test_lever_questions_are_read_from_the_text_beside_the_box():
    _, f = layout("lever")
    assert [f[r].label for r in ("e103", "e110", "e117")] == ["Current CTC", "Expected CTC", "Notice Period"]
    assert [classify(f[r]).key for r in ("e103", "e110", "e117")] == [FactKey.CURRENT_CTC, FactKey.EXPECTED_CTC, FactKey.NOTICE_PERIOD_DAYS]
    assert f["e124"].label.startswith("This is a 5 day work from office")
    assert all(f[r].required for r in ("e62", "e85", "e103", "e124")) and not f["e79"].required


def test_lever_choices_belong_to_the_question_above_them():
    snap, f = layout("lever_choices")
    assert f["e15"].label == "Which location are you applying for?" and f["e15"].options == ("Select...", "Bengaluru", "India")
    group = radio_groups(snap.form_fields())["e42"]
    assert group.label == "How many years of experience in Java do you have?" and group.required
    assert group.options == ["0 - 1 years of experience", "2 - 3 years of experience"]
    assert classify(f["e70"]).kind is FieldKind.DECLARATION and f["e70"].required
    assert not f["e87"].required, "being contacted about other jobs is a free choice"


def test_ashby_yes_no_buttons_are_one_question():
    snap, f = layout("ashby_choices")
    groups = radio_groups(snap.form_fields())
    visa, city = groups["e68"], groups["e73"]
    assert visa.label.startswith("Will you now or in the future require sponsorship") and visa.options == ["Yes", "No"]
    assert visa.required and not visa.answered and f["e68"].button
    assert city.label == "Based out of Bangalore" and city.answered
    assert groups["e107"].label.startswith("Data Consent: Do you agree") and groups["e107"].required
    assert groups["e90"].label == groups["e87"].label
    assert f["e62"].label == "Location"


def test_other_buttons_are_not_questions():
    snap, f = layout("ashby")
    assert {"e42", "e52", "e76", "e78", "e83"}.isdisjoint(f)
    assert not still_loading(snap)


def test_a_form_that_is_still_coming_is_waited_for():
    page = "### Page\n- Page URL: https://jobs.acme.example/1\n- Page Title: Acme\n### Snapshot\n```yaml\n{}\n```\n"
    assert still_loading(parse_tool_response(page.format('- generic [ref=e1]:\n  - heading "Engineer" [level=1] [ref=e2]\n  - paragraph [ref=e3]: Fetching application form')))
    assert still_loading(parse_tool_response(page.format('- contentinfo [ref=e1]:\n  - link "Privacy Policy" [ref=e2]:\n    - /url: /p')))
    assert not still_loading(parse_tool_response(page.format('- generic [ref=e1]:\n  - heading "Job not found" [level=1] [ref=e2]\n  - paragraph [ref=e3]: The job you requested was not found.')))


# ----------------------------------------------------------------------- real Chromium

ANSWERS = {"This is a 5 day work from office. Would that be comfortable for you?": "Yes", "Based out of Bangalore": "Yes",
           "How many years of experience in Java do you have?": "2 - 3 years of experience", "Current company": "Demo Ltd",
           "Will you now or in the future require sponsorship or a work visa?": "No",
           "Current CTC": "900000"}


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@pytest.fixture
def boards():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(PAGES)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def someone(**facts):
    from app.profile.models import CandidateFact, CandidateProfile, FactStatus

    known = {FactKey.FULL_NAME: "Demo Candidate", FactKey.EMAIL: "demo@example.com", FactKey.PHONE: "+91 9000000001", FactKey.COUNTRY: "India",
             **{FactKey(k): v for k, v in facts.items()}}
    return CandidateProfile.from_facts([CandidateFact(key=k, value=v, status=FactStatus.VERIFIED, source="user:synthetic") for k, v in known.items()])


async def _run(site, page, profile):
    """Fill until the review, answering what is asked. Returns the review, every question, and what the page holds."""
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import Command

    from app.browser.gateway import BrowserGateway, GatewayConfig
    from app.browser.mcp_client import connect
    from app.config import get_settings
    from app.workflow.application_graph import Services, build_application_graph

    root = get_settings().upload_root
    root.mkdir(parents=True, exist_ok=True)
    resume = root / "Layout Demo.pdf"
    resume.write_bytes(b"%PDF-1.4\n%%EOF\n")
    seen = {}
    try:
        async with connect(os.environ.get("AJA_MCP_URL", "http://127.0.0.1:8931/mcp")) as client:
            gateway = BrowserGateway(client, GatewayConfig(frozenset({"127.0.0.1"}), root, frozenset({".pdf"}), 10**6))
            await gateway.connect()
            graph = build_application_graph(gateway, profile, InMemorySaver(), Services())
            cfg = {"configurable": {"thread_id": page}, "recursion_limit": 80}
            state = {"task_id": page, "url": f"{site}/{page}", "resume_path": str(resume), "resume_label": "Main", "resume_filename": resume.name}
            for _ in range(8):
                out = await graph.ainvoke(state, cfg)
                assert "__interrupt__" in out, (out.get("status"), [(q["label"], q["reason"], q["outcome"]) for q in out.get("questions", [])])
                ask = out["__interrupt__"][0].value
                if ask["kind"] == "approve_submit":
                    break
                reply, declared = {}, {}
                for q in ask["questions"]:
                    label = q["label"].replace("✱", "").replace("*", "").strip()
                    seen[label] = q
                    if q["outcome"] == "user_only":
                        options = q.get("options") or []
                        declared[q["ref"]] = next((o for o in options if o in {"I agree", "I acknowledge", "I don't wish to answer"}), "true")
                    else:
                        reply[q["ref"]] = ANSWERS.get(label, "Pune" if "City" in label else "x")
                state = Command(resume={"answers": reply, "declared": declared})
            held = await client.call("browser_evaluate", {"function": """() => 'GOT' + JSON.stringify({
                boxes: Object.fromEntries([...document.querySelectorAll('input,select,textarea')].filter(x => !['file','hidden','checkbox','radio'].includes(x.type))
                    .map(x => [x.name || x.id, x.value])),
                ticked: [...document.querySelectorAll('input:checked')].map(x => x.closest('label,div').innerText.trim()),
                yesno: [...document.querySelectorAll('._yesno_1')].map(x => x.dataset.v || ''),
                got: window.got || {}, files: [...document.querySelectorAll('input[type=file]')].map(x => x.files.length), url: location.pathname, title: document.body.innerText.slice(0, 40)}) + 'END'"""})
            raw = held.split("GOT", 1)[1].split("END", 1)[0]
            return ask, seen, json.loads(raw.replace('\\\\', '\0').replace('\\"', '"').replace('\0', '\\'))
    finally:
        resume.unlink(missing_ok=True)


@pytest.mark.integration
async def test_a_lever_form_is_filled_and_stops_before_sending(boards, profile):
    ask, seen, page = await _run(boards, "lever.html", profile)
    assert ask["kind"] == "approve_submit", [(q["label"], q["reason"]) for q in ask.get("questions", [])]
    assert page["files"] == [1] and ask["resume"]["file"] == "Layout Demo.pdf"
    assert page["boxes"]["cards[a][field2]"] == "Yes" and "60" in page["boxes"]["cards[a][field1]"]
    assert "2 - 3 years of experience" in page["ticked"]
    assert page["boxes"]["opportunityLocationId"] == "Bengaluru", "from the preferred cities in the profile"


@pytest.mark.integration
async def test_an_ashby_form_is_filled_and_stops_before_sending(boards, profile):
    ask, seen, page = await _run(boards, "ashby.html", profile)
    assert ask["kind"] == "approve_submit", [(q["label"], q["reason"]) for q in ask.get("questions", [])]
    assert page["files"] == [0, 1], "the resume goes in the Resume box, not in the one that fills other boxes"
    assert page["yesno"] == ["No", "Yes"] and page["ticked"] == ["I agree"]
    assert page["boxes"]["_systemfield_name"] != "WRONG BOX"


@pytest.mark.integration
@pytest.mark.parametrize("city", ["Bangalore", "Bengaluru", "Pune"])
async def test_a_greenhouse_form_gets_its_city(boards, city):
    """On the first real form the city list showed five places called Bangalore. None was picked, and the review opened
    with the required box empty, because a second try at the phone box threw the first problem away."""
    ask, seen, page = await _run(boards, "greenhouse.html", someone(current_city=city))
    assert ask["kind"] == "approve_submit", [(q["label"], q["reason"]) for q in ask.get("questions", [])]
    assert page["got"]["city"] == {"Pune": "Pune, Maharashtra, India"}.get(city, f"{city}, Karnataka, India"), (page, seen.keys())
    assert page["got"]["country"] == "India +91" and page["got"]["resume"] == "Layout Demo.pdf"
    assert page["got"]["notice"] == "I acknowledge" and page["got"]["gender"] == "I don't wish to answer"
    assert not [e for e in ask["empty"] if e["required"]], ask["empty"]


@pytest.mark.integration
async def test_a_required_box_that_stays_empty_is_asked_about(boards):
    ask, seen, page = await _run(boards, "greenhouse.html", someone(current_city="Atlantis"))
    assert "Location (City)" in seen, "the city isn't in the list, so the user is asked"
    assert ask["kind"] != "approve_submit" or not [e for e in ask["empty"] if e["required"]]


def test_the_list_of_companies_is_well_formed():
    from app.discovery.boards import FEEDS, known_boards

    boards = known_boards()
    assert len(boards) >= 100 and {b.ats for b in boards} == set(FEEDS)
    assert len({(b.ats, b.token) for b in boards}) == len(boards) and all(b.name for b in boards)
