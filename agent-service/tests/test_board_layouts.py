"""Forms laid out like real Lever and Ashby forms, looked at on 24 December 2026 (tests/layouts, test-pages/boards).

    pytest tests/test_board_layouts.py                       # reading the layouts
    pytest -m integration tests/test_board_layouts.py        # filling local copies in real Chromium

The companies, names and answers are made up.
"""

from __future__ import annotations

import base64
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


def test_what_is_asked_twice_is_the_applicants_twice():
    """A real form asked for pay and notice period once as text and once as a list. The user was asked all six."""
    from app.forms.planner import Outcome, build_plan, real_options, twins

    snap, f = layout("lever_twice")
    fields = snap.form_fields()
    assert twins(fields) == {"e53": "e23"}, "two text boxes for the same pay: one question"
    assert real_options(f["e63"].options) == ["< 10 LPA", "10 - 15 LPA", "15 - 20 LPA"]
    plan = {d.field.ref: d for d in build_plan(fields, someone(current_ctc="9 LPA", expected_ctc="15 LPA", notice_period_days=60)).decisions}
    values = {r: d.action.value for r, d in plan.items() if d.action}
    assert values["e23"] == values["e53"] == "9 LPA" and values["e33"] == "15 LPA"
    assert values["e63"] == "15 - 20 LPA" and values["e73"] == "60 days"
    assert plan["e82"].outcome is Outcome.NEEDS_USER and "ambiguous" in plan["e92"].reason, "a name could be a referee's"


@pytest.mark.parametrize(("said", "chosen"), [("9.5 LPA", "< 10 LPA"), ("1200000", "10 - 15 LPA"), ("12,00,000", "10 - 15 LPA"), ("15 lakhs", "15 - 20 LPA"),
                                             ("30 LPA", None), ("as per company norms", None), ("12", "10 - 15 LPA")])
def test_pay_is_matched_to_the_range_it_falls_in(said, chosen):
    from app.forms.planner import match_option
    from app.profile.models import CandidateFact, FactStatus

    fact = CandidateFact(key=FactKey.EXPECTED_CTC, value=said, status=FactStatus.VERIFIED, source="user:synthetic")
    assert match_option(fact, ("Select...", "< 10 LPA", "10 - 15 LPA", "15 - 20 LPA"))[0] == chosen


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

FAMILIAR = "In our pursuit of AI-driven advancements, how would you rate your overall familiarity with artificial intelligence (AI) concepts and tools?"
ANSWERS = {"This is a 5 day work from office. Would that be comfortable for you?": "Yes", "Based out of Bangalore": "Yes",
           "How many years of experience in Java do you have?": "2 - 3 years of experience", "Current company": "Demo Ltd",
           "Will you now or in the future require sponsorship or a work visa?": "No",
           "Current CTC": "900000", "How did you hear about us?": "LinkedIn", FAMILIAR: "4 - Very familiar (e.g., regularly incorporate AI tools into your work)"}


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


async def _run(site, page, profile, then=None, asked=None, conn=None):
    """Fill until the review, answering what is asked. Returns the review, every question, and what the page holds;
    with ``then``, what that makes of the review instead."""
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
    seen = {} if asked is None else asked
    try:
        async with connect(os.environ.get("AJA_MCP_URL", "http://127.0.0.1:8931/mcp")) as client:
            gateway = BrowserGateway(client, GatewayConfig(frozenset({"127.0.0.1"}), root, frozenset({".pdf"}), 10**6))
            await gateway.connect()
            graph = build_application_graph(gateway, profile, InMemorySaver(), Services(conn=conn))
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
            if then is not None:
                return await then(lambda reply: graph.ainvoke(Command(resume=reply), cfg), client, ask)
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
async def test_an_upload_that_got_stuck_is_helped_by_loading_the_page_again(boards):
    """Seen on a real Greenhouse form: the line broke for a moment, and the page waited forever, without its Attach button."""
    me = someone(current_city="Bangalore", linkedin_url="https://linkedin.com/in/demo", current_ctc="8.4 LPA", expected_ctc="14 LPA", gender="Male", transgender="No", veteran="No",
                 ethnicity="South Asian (Bangladeshi / Indian / Nepali / Pakistani)", knows_someone_there="No")

    async def look(go, client, ask):
        held = await client.call("browser_evaluate", {"function": "() => 'GOT' + JSON.stringify([got.resume, document.querySelector('#first_name')?.value || '']) + 'END'"})
        return ask, held

    ask, held = await _run(boards, "greenhouse_full.html?stuck=1", me, then=look)
    assert "Layout Demo.pdf" in held.replace('\\', "") and "error" not in str(ask.get("upload_problem") or "") and not ask.get("upload_problem"), (held, ask.get("upload_problem"))


@pytest.mark.integration
async def test_the_form_that_asked_twelve_questions_asks_one_and_agrees_with_the_press_that_sends(boards):
    """24 Dec 2026, the user in front of twelve questions: "I gave him for the one job. It should have remembered it." """
    me = someone(current_city="Bangalore", linkedin_url="https://linkedin.com/in/demo", current_ctc="8.4 LPA", expected_ctc="14 LPA", gender="Male", transgender="No", veteran="No",
                 ethnicity="South Asian (Bangladeshi / Indian / Nepali / Pakistani)", knows_someone_there="No")

    async def send(go, client, ask):
        assert [(a["value"], a["done"]) for a in ask["agree"]] == [("I acknowledge receipt of the Applicant Privacy Notice.", False), ("true", False)]
        before = await client.call("browser_evaluate", {"function": "() => 'BEFORE' + JSON.stringify([!!got.notice, document.querySelector('#consent').checked])"})
        assert "BEFORE[false,false]" in before, "nothing is agreed to before the press that sends"
        out = await go({"approve": True, "nonce": ask["nonce"]})
        held = await client.call("browser_evaluate", {"function": "() => 'SENT' + btoa(unescape(encodeURIComponent(JSON.stringify({...window.sent, presses: window.presses})))) + 'END'"})
        return ask, out["status"], json.loads(base64.b64decode(held.split("SENT", 1)[1].split("END", 1)[0]))

    asked = {}
    ask, status, sent = await _run(boards, "greenhouse_full.html", me, then=send, asked=asked)
    assert list(asked) == ["How did you hear about us?", FAMILIAR], "a pasted link doesn't say where it was found, and there is no resume here to pick by"
    assert status == "submitted" and sent["presses"] == 1 and sent["consent"] is True and sent["notice"].startswith("I acknowledge")
    assert sent["gender"] == ["Male"] and sent["trans"] == ["No"] and sent["veteran"] == ["No, I am not a veteran"] and sent["race"] == ["South Asian (Bangladeshi / Indian / Nepali / Pakistani)"]
    assert sent["knows"] == "No"
    shown = {f["label"].strip("* "): f for f in ask["filled"]}
    assert shown["What is your current compensation"]["value"] == "8.4 LPA" and shown["I identify my gender as:"]["check"]


MANY = dict(current_city="Bangalore", linkedin_url="https://linkedin.com/in/demo", current_ctc="8.4 LPA", expected_ctc="14 LPA", gender="Male", transgender="No", veteran="No",
             ethnicity="South Asian (Bangladeshi / Indian / Nepali / Pakistani)", knows_someone_there="No", preferred_locations=["Bangalore", "Pune", "Hyderabad"])


@pytest.mark.integration
async def test_the_site_mails_a_code_and_the_form_is_kept_until_the_user_typed_it(boards):
    """The app once opened the next job while the user was typing the code. Another time he took control,
    typed it and gave the browser back, and the app looked for a submit button on the thank-you page."""
    type_it = """() => { [...'K7Q2M9XA'].forEach((c, i) => { document.querySelector('#security-input-' + i).value = c }); document.querySelector('#submit').click(); return 1 }"""

    async def send(go, client, ask):
        out = await go({"approve": True, "nonce": ask["nonce"]})
        assert "__interrupt__" in out, out.get("status")
        [q] = out["__interrupt__"][0].value["questions"]
        assert q["key"] == "site_code" and "mailed you a code" in q["reason"], q
        out = await go({"answers": {}})  # pressed too early: the site still wants it, so the form stays
        assert out["__interrupt__"][0].value["questions"][0]["key"] == "site_code"
        boxes = await client.call("browser_evaluate", {"function": "() => 'TYPED' + [...document.querySelectorAll('[id^=security-input]')].map(x => x.value).join('') + 'END'"})
        assert "TYPEDEND" in boxes, "the app never types into the code boxes"
        await client.call("browser_evaluate", {"function": type_it})  # the user, on the site's page
        out = await go({"answers": {}})
        return out["status"], [e["kind"] for e in out["events"]]

    seen = {}
    status, events = await _run(boards, "greenhouse_full.html?code=1", someone(**MANY), then=send, asked=seen)
    assert status == "submitted" and events.count("site_code") >= 1


@pytest.mark.integration
async def test_one_of_the_user_s_cities_goes_into_a_short_list(boards):
    """"What is your preferred location?": all three cities were typed into it, nothing matched, and it asked again and again."""
    seen = {}
    ANSWERS["How many years of experience you have in Micro-services/ Spring Boot?"] = "0-3yrs"
    ask, _, page = await _run(boards, "greenhouse_full.html?ask=1", someone(**MANY), asked=seen)
    assert "What is your preferred location?" not in seen and page["got"]["prefer"] == "Bengaluru", (seen.keys(), page["got"])


@pytest.mark.integration
@pytest.mark.parametrize(("school", "goes_in"), [("Example University of Technology (EUT), Burla", "0 - Other"), ("Example Institute of Technology", "Example Institute of Technology")])
async def test_job_and_school_boxes_come_from_the_profile(boards, pg, school, goes_in):
    """A real form asked for the company, the title and the school, put the years of college at the company, and asked for
    the school five times, because its list doesn't have the user's university. "0 - Other" was the answer."""
    from app.profile.models import FactStatus
    from app.profile.store import ProfileItem, approve_answer, save_item

    ok = {"status": FactStatus.VERIFIED, "source": "user:synthetic"}
    save_item(pg, ProfileItem(kind="experience", title="Engineer", organization="Initech", start_date="2024-08-12", is_current=True, **ok))
    save_item(pg, ProfileItem(kind="education", title="Bachelor of Technology in Electronics", organization=school, start_date="2019-07-01", end_date="2023-06-30", **ok))
    approve_answer(pg, "start date year", "2019", [])  # typed once for a school: it must not go in at the company
    approve_answer(pg, "end date month", "June", [])
    seen = {}
    ask, _, page = await _run(boards, "greenhouse_full.html?work=1", someone(**MANY), asked=seen, conn=pg)
    boxes, got = page["boxes"], page["got"]
    assert not {"Company name", "Title", "School", "Degree", "Discipline", "Start date month", "Start date year", "End date month", "End date year"} & set(seen), [(k, q["reason"]) for k, q in seen.items()]
    assert (boxes["company-name-0"], boxes["title-0"], got["sm"], boxes["start-date-year-0"]) == ("Initech", "Engineer", "August", "2024")
    assert any("Current role" in t for t in page["ticked"]) and not boxes["end-date-year-0"] and "em" not in got
    assert (got["school"], got["degree"], got["disc"], got["esm"], boxes["esy"], got["eem"], boxes["eey"]) == (goes_in, "Bachelor's Degree", "Electronics", "July", "2019", "June", "2023")
    shown = {f["label"].strip("* "): f for f in ask["filled"]}
    assert shown["School"]["value"] == goes_in and ("isn't on this company's list" in shown["School"].get("check", "")) == (goes_in == "0 - Other")


@pytest.mark.integration
async def test_a_required_box_that_stays_empty_is_asked_about(boards):
    ask, seen, page = await _run(boards, "greenhouse.html", someone(current_city="Atlantis"))
    assert "Location (City)" in seen, "the city isn't in the list, so the user is asked"
    assert ask["kind"] != "approve_submit" or not [e for e in ask["empty"] if e["required"]]


@pytest.mark.integration
async def test_a_check_that_opens_after_send_is_waited_for_and_send_is_pressed_once(boards, profile):
    """The first real application: the picture check opened a moment after the click, the app had already looked, said
    "didn't confirm" and opened the next job."""
    async def send(go, client, ask):
        out = await go({"approve": True, "nonce": ask["nonce"]})
        assert "__interrupt__" in out, (out["status"], [e for e in out["events"][-4:]], out.get("notes"))
        [q] = out["__interrupt__"][0].value["questions"]
        assert q["key"] == "human_check" and "won't be sent again" in q["reason"]
        await client.call("browser_evaluate", {"function": "() => { window.checkDone(); return 1 }"})  # the user does the check
        out = await go({"answers": {}})
        presses = await client.call("browser_evaluate", {"function": "() => 'PRESSED' + window.presses"})
        return out["status"], "PRESSED1" in presses

    assert await _run(boards, "lever.html", profile, then=send) == ("submitted", True)


@pytest.mark.integration
async def test_what_earlier_forms_wrote_in_the_page_log_does_not_stop_the_next_one(boards):
    """24 Dec 2026: seven real forms in a row stopped at once with "Server-sent event exceeded the 1048576 byte limit"."""
    from app.browser.mcp_client import connect

    async with connect(os.environ.get("AJA_MCP_URL", "http://127.0.0.1:8931/mcp")) as client:
        await client.call("browser_navigate", {"url": f"{boards}/greenhouse.html"})
        await client.call("browser_evaluate", {"function": "() => { for (let i = 0; i < 150; i++) console.info('[AJA-FIELDS] ' + 'x'.repeat(20000)); return 1 }"})
        assert len(await client.call("browser_console_messages", {"level": "info", "all": True})) > 2_000_000
    ask, _, page = await _run(boards, "greenhouse.html", someone(current_city="Pune"))
    assert ask["kind"] == "approve_submit" and page["got"]["city"] == "Pune, Maharashtra, India"


def test_the_list_of_companies_is_well_formed():
    from app.discovery.boards import FEEDS, known_boards

    boards = known_boards()
    assert len(boards) >= 100 and {b.ats for b in boards} == set(FEEDS)
    assert len({(b.ats, b.token) for b in boards}) == len(boards) and all(b.name for b in boards)
