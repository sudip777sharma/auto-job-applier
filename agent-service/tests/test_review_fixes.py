"""Fake-browser regression tests for the reviewer's gate findings (docs/REVIEW_GATES.md).

These are NOT the reviewer's gates. The gates run in real Chromium
(tests/test_review_gates*.py); these pin the same behaviour against the
in-memory fake so the default suite catches a regression without a browser.
"""

from __future__ import annotations

import json
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.browser.gateway import BrowserGateway, GatewayConfig
from app.workflow.application_graph import Services, build_application_graph
from tests.fakes import El, FakeMcp, FakePage

URL = "http://127.0.0.1:8765/apply"


def cfg(task):
    return {"configurable": {"thread_id": task}, "recursion_limit": 60}


def plain_page() -> FakePage:
    def on_submit(page: FakePage) -> None:
        page.texts.append("Sent count %d" % (sum("Sent count" in t for t in page.texts) + 1))

    return FakePage(url=URL, title="t", heading="Java Developer at Acme", elements=[
        El("textbox", "Full Name", "e2", required=True), El("textbox", "Email", "e3", required=True),
        El("button", "Submit application", "e4", on_click=on_submit)])


async def gateway_for(client, root, hosts=frozenset({"127.0.0.1"})):
    gw = BrowserGateway(client, GatewayConfig(hosts, root, frozenset({".pdf"}), 1_000_000))
    await gw.connect()
    return gw


async def run(client, root, profile, saver, value, task="t"):
    graph = build_application_graph(await gateway_for(client, root), profile, saver)
    result = await graph.ainvoke(value, cfg(task))
    return result, (result["__interrupt__"][0].value if "__interrupt__" in result else None)


def first_time_next(ask):
    """The one question round 4 adds: a Next button seen for the first time on this site and step."""
    qs = (ask or {}).get("questions") or []
    return qs[0] if ask and ask["kind"] == "needs_input" and len(qs) == 1 and qs[0]["outcome"] == "confirm_next" \
        and "first time" in qs[0]["reason"] else None


async def run_past_next(client, root, profile, saver, value, task="t"):
    """``run``, answering "next" to first-time Next questions, as a user who checked the button would."""
    result, ask = await run(client, root, profile, saver, value, task)
    while q := first_time_next(ask):
        result, ask = await run(client, root, profile, saver, Command(resume={"answers": {q["ref"]: "next"}}), task)
    return result, ask


# --------------------------------------------------------------------------- A. submission safety


async def test_g8_crash_after_click_then_restart_submits_once(profile, upload_root):
    mcp, saver = FakeMcp(plain_page()), InMemorySaver()
    _, ask = await run(mcp, upload_root, profile, saver, {"task_id": "t", "url": URL})
    assert ask["kind"] == "approve_submit"

    class DiesAfterClick:
        clicked = False

        async def list_tools(self):
            return await mcp.list_tools()

        async def call(self, name, arguments):
            if self.clicked:
                raise ConnectionError("process died")
            out = await mcp.call(name, arguments)
            self.clicked = name == "browser_click"
            return out

    with pytest.raises(ConnectionError):
        await run(DiesAfterClick(), upload_root, profile, saver,
                  Command(resume={"approve": True, "nonce": ask["nonce"]}))
    result, _ = await run(mcp, upload_root, profile, saver, None)  # restart: same checkpoint, new gateway
    assert result["status"] == "submitted_unconfirmed"
    assert sum("Sent count" in t for t in mcp.page.texts) == 1
    assert result["events"][-1]["kind"] == "submit_attempt_found"


@pytest.mark.parametrize("change", ["heading", "value"])
async def test_g4_changed_page_goes_back_to_review(profile, upload_root, change):
    mcp, saver = FakeMcp(plain_page()), InMemorySaver()
    _, ask = await run(mcp, upload_root, profile, saver, {"task_id": "t", "url": URL})
    if change == "heading":
        mcp.page.heading = "Unpaid Intern at Other Co"
    else:
        mcp.page.find("e2").value = "Wrong Person"
    result, again = await run(mcp, upload_root, profile, saver, Command(resume={"approve": True, "nonce": ask["nonce"]}))
    assert not any("Sent count" in t for t in mcp.page.texts)
    assert again["kind"] == "approve_submit" and again["nonce"] != ask["nonce"]
    assert "changed_since_review" in [e["kind"] for e in result["events"]]
    if change == "heading":
        assert again["page_heading"] == "Unpaid Intern at Other Co"
    else:
        assert mcp.page.find("e2").value == "Demo Candidate"  # refilled before the new review


# --------------------------------------------------------------------------- B. data safety


def framed_page(frame_host: str | None) -> FakePage:
    """Shape of Playwright MCP 0.0.88 output: frame refs are f-prefixed and the iframe carries /baseURI."""
    frame = El("iframe", "", "e3", base_uri=f"http://{frame_host}:8765/plain" if frame_host else None, children=[
        El("textbox", "Full Name", "f1e2", required=True), El("textbox", "Email", "f1e3", required=True),
        El("button", "Submit application", "f1e4")])
    if frame_host is None:
        frame.base_uri = None
    return FakePage(url=URL, title="t", heading="Careers", elements=[frame])


async def test_g5_nothing_is_typed_into_a_frame_from_an_unapproved_host(profile, upload_root):
    from app.core.errors import DomainNotApproved

    mcp = FakeMcp(framed_page("localhost"))
    with pytest.raises(DomainNotApproved) as err:
        await run(mcp, upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert err.value.detail["host"] == "localhost"
    assert not any(c[0] in {"browser_fill_form", "browser_click"} for c in mcp.calls)


async def test_g5_gateway_refuses_a_frame_ref_directly(profile, upload_root):
    from app.core.errors import DomainNotApproved, PolicyViolation

    mcp = FakeMcp(framed_page("localhost"))
    gw = await gateway_for(mcp, upload_root)
    await gw.navigate(URL)
    await gw.snapshot()
    with pytest.raises(DomainNotApproved):
        await gw.fill_fields([{"target": "f1e3", "name": "Email", "type": "textbox", "value": "x@example.com"}])
    mcp.page = framed_page(None)
    await gw.snapshot()
    with pytest.raises(PolicyViolation):
        await gw.click("f1e2", "Full Name")


async def test_g5_frame_from_an_approved_host_is_filled(profile, upload_root):
    mcp = FakeMcp(framed_page("127.0.0.1"))
    _, ask = await run(mcp, upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert mcp.page.find("f1e3").value == "candidate@example.com"
    assert ask["kind"] == "approve_submit"


async def test_g6_applicant_details_stay_out_of_an_emergency_contact_section(profile, upload_root):
    from app.forms.engine import fill_known_fields

    page = FakePage(url=URL, title="t", elements=[
        El("textbox", "Email", "e2"),
        El("group", "Emergency contact", "e3", children=[El("textbox", "Name", "e4"), El("textbox", "Phone number", "e5")]),
        El("button", "Submit application", "e6")])
    mcp = FakeMcp(page)
    gw = await gateway_for(mcp, upload_root)
    await gw.navigate(URL)
    report = await fill_known_fields(gw, profile)
    assert page.find("e2").value == "candidate@example.com"
    assert page.find("e4").value is None and page.find("e5").value is None
    reasons = {d.field.label: d.reason for d in report.plan.decisions}
    assert "someone else" in reasons["Name"]


# --------------------------------------------------------------------------- C. runs on the laptop


async def test_p1_a_slow_model_call_does_not_block_the_event_loop(pg, upload_root):
    """While the model thinks, other coroutines (MCP's ping replies among them) keep running."""
    import asyncio
    import time

    from app.discovery.service import Pacing, discover
    from app.llm.tasks import JobAnalysis

    class SlowLlm:
        model, calls = "slow", []

        def complete(self, task, system, user, schema, **kw):
            time.sleep(1.0)
            return JobAnalysis(title="Java Developer", company="Acme")

    page = FakePage(url=URL, title="Java Developer", heading="Java Developer",
                    texts=["Acme in Pune needs Java and Spring Boot with two years of experience building services."],
                    elements=[])
    gw = await gateway_for(FakeMcp(page), upload_root)
    gaps: list[float] = []

    async def ticker():
        last = time.perf_counter()
        while True:
            await asyncio.sleep(0.05)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    tick = asyncio.create_task(ticker())
    try:
        report = await discover(gw, pg, SlowLlm(), url=URL, pacing=Pacing(0, 0))
    finally:
        tick.cancel()
    assert report.analyzed
    assert max(gaps) < 0.5, f"event loop stalled for {max(gaps):.2f} s"


async def test_p4_retry_after_approving_the_domain_is_not_a_duplicate(pg, profile, upload_root):
    from app.core.errors import DomainNotApproved
    from app.storage import repository as repo
    from app.workflow.application_graph import Services

    url = "http://localhost:8765/apply"
    job = repo.upsert_job(pg, source="ats", source_job_id="1", url=url, company="Acme", title="Java Developer")
    mcp = FakeMcp(FakePage(url=url, title="t", elements=[El("textbox", "Full Name", "e2")]))
    gw = await gateway_for(mcp, upload_root)

    async def apply(task):
        graph = build_application_graph(gw, profile, InMemorySaver(), Services(conn=pg))
        return await graph.ainvoke({"task_id": task, "url": url, "job_id": job}, cfg(task))

    with pytest.raises(DomainNotApproved):
        await apply("first")
    assert pg.execute("SELECT count(*) AS n FROM applications").fetchone()["n"] == 0
    gw.set_allowed_hosts(frozenset({"127.0.0.1", "localhost"}))
    assert (await apply("second")).get("status") != "duplicate"


def test_p2_launcher_runs_mcp_inside_the_document_store(monkeypatch, tmp_path):
    from app import launcher
    from app.config import Settings

    seen = {}
    monkeypatch.setattr(launcher.shutil, "which", lambda _: "/usr/bin/npx")
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda cmd, **kw: seen.update(cmd=cmd, **kw))
    s = Settings(upload_root=tmp_path / "docs", browser_profile_dir=tmp_path / "profile")
    launcher.start_mcp(s)
    assert seen["cwd"] == s.upload_root and s.upload_root.is_dir()
    assert "--allow-unrestricted-file-access" not in seen["cmd"]


# --------------------------------------------------------------------------- D. real forms


def with_city(profile):
    from app.profile.models import CandidateFact, FactKey, FactStatus

    city = CandidateFact(key=FactKey.CURRENT_CITY, value="Pune", status=FactStatus.VERIFIED, source="user:synthetic")
    return profile.__class__.from_facts([*profile.facts.values(), city])


async def test_g1_custom_dropdown_does_not_block_later_fields(profile, upload_root):
    from app.forms.engine import fill_known_fields

    profile = with_city(profile)
    page = FakePage(url=URL, title="t", elements=[
        El("textbox", "Full Name", "e2"),
        El("combobox", "Location", "e3"),  # input role=combobox: no options until typed into
        El("textbox", "Email", "e4"), El("button", "Submit application", "e5")])
    mcp = FakeMcp(page)
    gw = await gateway_for(mcp, upload_root)
    await gw.navigate(URL)
    report = await fill_known_fields(gw, profile)
    assert page.find("e4").value == "candidate@example.com"
    assert [m.action.label for m in report.mismatches] == ["Location"]
    assert "pick it yourself" in report.mismatches[0].reason
    assert not page.find("e3").value  # half-typed text is cleared


async def test_g1_custom_dropdown_option_is_picked_and_verified(profile, upload_root):
    from app.forms.engine import fill_known_fields

    profile = with_city(profile)
    combo = El("combobox", "Location", "e3")
    page = FakePage(url=URL, title="t", elements=[El("generic", "", "e2", children=[combo]),
                                                  El("button", "Submit application", "e9")])

    def pick(p):
        combo.value = "Pune"
        p.elements[0].children = [combo]

    def opened(p):  # typing opens a listbox, like react-select
        p.elements[0].children = [combo, El("listbox", "", "e6", children=[
            El("option", "Pune", "e7", on_click=pick), El("option", "Mumbai", "e8")])]

    combo.on_click = opened
    gw = await gateway_for(FakeMcp(page), upload_root)
    await gw.navigate(URL)
    report = await fill_known_fields(gw, profile)
    assert report.mismatches == [] and [a.label for a in report.filled] == ["Location"]


def steps_page() -> FakePage:
    def on_submit(page):
        page.texts.append("Sent count 1")

    page = FakePage(url=URL, title="t", heading=None, elements=[])
    step2 = [El("textbox", "Email", "e5", required=True), El("button", "Submit application", "e6", on_click=on_submit)]

    def go_next(p):
        p.elements = step2

    page.elements = [El("textbox", "Full Name", "e2", required=True), El("button", "Next", "e3", on_click=go_next)]
    page.controls = [button_report("Next", "button")]
    return page


def button_report(label, type_, *, tag="button", in_form=True, inline_submit=False, handlers="none"):
    return {"tag": tag, "type": type_, "label": label, "in_form": in_form, "inline_submit": inline_submit,
            "handlers": handlers}


async def test_g2_multi_step_form_reviews_only_on_the_final_step(profile, upload_root):
    mcp = FakeMcp(steps_page(), harness=True)
    result, ask = await run_past_next(mcp, upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert ask["kind"] == "approve_submit" and ask["submit_label"] == "Submit application"
    assert {f["value"] for f in ask["filled"]} >= {"Demo Candidate", "candidate@example.com"}
    assert "next_step" in [e["kind"] for e in result["events"]]


async def test_g2_no_submit_and_no_next_asks_instead_of_approving(profile, upload_root):
    page = FakePage(url=URL, title="t", elements=[El("textbox", "Full Name", "e2")])
    _, ask = await run(FakeMcp(page), upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert ask["kind"] == "needs_input"
    assert ask["questions"][0]["outcome"] == "no_submit"


async def test_g3_every_empty_field_is_shown_before_approval(profile, upload_root):
    page = FakePage(url=URL, title="t", elements=[
        El("textbox", "Full Name", "e2", required=True), El("textbox", "Phone*", "e3"),
        El("button", "Resume*", "e4"), El("textbox", "Why do you want this job?*", "e5"),
        El("textbox", "Twitter handle", "e6"), El("button", "Submit application", "e7")])
    profile_no_phone = profile.__class__.from_facts(f for f in profile.facts.values() if f.key.value != "phone")
    _, ask = await run(FakeMcp(page), upload_root, profile_no_phone, InMemorySaver(), {"task_id": "t", "url": URL})
    labels = {q["label"] for q in ask["questions"]}
    assert {"Phone*", "Resume*", "Why do you want this job?*"} <= labels
    # Optional empty fields, and values the agent didn't type, appear at review.
    page.find("e3").value, page.find("e5").value = "9876543210", "Because."
    page.elements = [e for e in page.elements if e.ref != "e4"]
    _, review = await run(FakeMcp(page), upload_root, profile_no_phone, InMemorySaver(), {"task_id": "t2", "url": URL},
                          task="t2")
    assert review["kind"] == "approve_submit"
    assert [e["label"] for e in review["empty"]] == ["Twitter handle"]
    assert {"Phone*", "Why do you want this job?*"} <= {e["label"] for e in review["on_page"]}


def greenhouse_page() -> FakePage:
    """Shape of a live Greenhouse posting as Playwright MCP 0.0.88 renders it."""
    def row(n, text, field):
        return El("generic", "", f"e{n}", children=[El("generic", "", f"e{n + 1}", value=text), field])

    return FakePage(url=URL, title="t", heading="Backend Engineer", elements=[
        El("button", "Apply", "e2"),
        row(10, "First Name*", El("textbox", "First Name", "e12")),
        row(13, "Last Name*", El("textbox", "Last Name", "e15")),
        row(16, "Email*", El("textbox", "Email", "e18")),
        El("group", "Resume/CV", "e20", children=[El("button", "Attach", "e21"), El("button", "Attach", "e22")]),
        row(30, "Why Acme?*", El("textbox", "Why Acme?", "e32")),
        row(33, "Do you require visa sponsorship?*", El("combobox", "Do you require visa sponsorship?", "e35")),
        El("button", "Submit application", "e40")])


@pytest.mark.parametrize("harness", [True, False])
async def test_p3_greenhouse_shape_reaches_an_honest_review(profile, upload_root, harness):
    page = greenhouse_page()
    if harness:
        page.inventory = [{"tag": "input", "type": "file", "id": "f", "name": "", "autocomplete": "", "label": "Attach",
                           "role": "button", "required": False, "disabled": False, "group": "Resume/CV"}]
    mcp = FakeMcp(page, harness=harness)
    _, ask = await run(mcp, upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    shown = str(ask)
    for label in ("Why Acme", "visa sponsorship", "Resume"):
        assert label in shown, label
    assert page.find("e12").value == "Demo" and page.find("e15").value == "Candidate"


async def test_p3_submit_is_the_button_after_the_fields_not_the_apply_scroller():
    from app.browser.snapshot import parse_tool_response
    from app.workflow.application_graph import _choose_submit

    snap = parse_tool_response(greenhouse_page().render())
    assert _choose_submit(snap).name == "Submit application"


async def test_g7_answer_survives_a_re_render(profile, upload_root):
    page = FakePage(url=URL, title="t", elements=[El("textbox", "Favourite framework", "e3", required=True),
                                                  El("button", "Submit application", "e9")])
    mcp, saver = FakeMcp(page), InMemorySaver()
    _, ask = await run(mcp, upload_root, profile, saver, {"task_id": "t", "url": URL})
    ref = next(q["ref"] for q in ask["questions"] if q["label"] == "Favourite framework")
    page.elements[0] = El("textbox", "Favourite framework", "e7", required=True)  # re-render: new element, new ref
    await run(mcp, upload_root, profile, saver, Command(resume={"answers": {ref: "Spring"}}))
    assert page.find("e7").value == "Spring"


# --------------------------------------------------------------------------- extras


def test_outgoing_copy_has_a_human_name_inside_the_upload_root(upload_root):
    from app.workflow.application_graph import outgoing_copy

    stored = upload_root / ("a" * 64 + ".pdf")
    stored.write_bytes(b"%PDF-1.4 synthetic")
    out = outgoing_copy(stored, upload_root, "task-1", "../../Demo Candidate: Resume (Java)?.PDF")
    assert out.name == "Demo Candidate Resume (Java).pdf"
    assert out.resolve().is_relative_to(upload_root.resolve()) and out.read_bytes() == stored.read_bytes()


async def test_indeed_apply_is_never_automated(profile, upload_root):
    from app.core.errors import PolicyViolation

    url = "https://smartapply.indeed.com/beta/indeedapply/form/contact-info"
    mcp = FakeMcp(FakePage(url=url, title="t", elements=[El("textbox", "Full Name", "e2")]))
    with pytest.raises(PolicyViolation):
        await run(mcp, upload_root, profile, InMemorySaver(), {"task_id": "t", "url": url})
    assert not any(c[0] in {"browser_navigate", "browser_fill_form"} for c in mcp.calls)


async def test_tool_errors_carry_the_servers_message(upload_root):
    from app.core.errors import ToolCallFailed

    mcp = FakeMcp(FakePage(url=URL, title="t", elements=[El("textbox", "Full Name", "e2")]))
    gw = await gateway_for(mcp, upload_root)
    await gw.navigate(URL)
    await gw.snapshot()
    mcp.page.elements = []  # the field is gone: the server reports why
    with pytest.raises(ToolCallFailed) as err:
        await gw.fill_fields([{"target": "e2", "name": "Full Name", "type": "textbox", "value": "x"}])
    assert "not found in the current page snapshot" in str(err.value)


def test_launcher_pins_playwright_mcp():
    from app.launcher import PLAYWRIGHT_MCP_VERSION

    assert PLAYWRIGHT_MCP_VERSION == "0.0.88"


# --------------------------------------------------------------------------- round 3


def one_page(button: El, report: dict | None, *, harness=True) -> FakePage:
    def sent(page):
        page.texts.append("Sent count 1")

    button.on_click = button.on_click or sent
    page = FakePage(url=URL, title="t", elements=[
        El("textbox", "Full Name", "e2", required=True), El("textbox", "Email", "e3", required=True), button])
    page.controls = [report] if report and harness else ([] if harness else None)
    return page


@pytest.mark.parametrize("label, report", [
    ("Continue", button_report("Continue", "submit")),                              # r1 itself
    ("Next", button_report("Next", "submit", tag="input")),                         # <input type=submit value=Next>
    ("Proceed", button_report("Proceed", "button", inline_submit=True)),           # onclick="this.form.submit()"
    ("Save and continue", None),                                                    # harness lists no such button
])
async def test_r1_a_next_like_button_that_can_submit_is_never_pressed(profile, upload_root, label, report):
    page = one_page(El("button", label, "e4"), report)
    mcp = FakeMcp(page, harness=True)
    _, ask = await run(mcp, upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert not any(c[0] == "browser_click" for c in mcp.calls)
    assert "Sent count 1" not in page.texts
    assert ask["kind"] == "needs_input" and ask["questions"][0]["outcome"] == "confirm_next"


async def test_r1_without_the_harness_next_is_never_pressed(profile, upload_root):
    page = one_page(El("button", "Next", "e4"), None, harness=False)
    mcp = FakeMcp(page)
    _, ask = await run(mcp, upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert not any(c[0] == "browser_click" for c in mcp.calls) and ask["questions"][0]["outcome"] == "confirm_next"


async def test_r1_user_says_the_control_submits_then_it_goes_through_review(profile, upload_root):
    page = one_page(El("button", "Continue", "e4"), button_report("Continue", "submit"))
    mcp, saver = FakeMcp(page, harness=True), InMemorySaver()
    _, ask = await run(mcp, upload_root, profile, saver, {"task_id": "t", "url": URL})
    _, review = await run(mcp, upload_root, profile, saver,
                          Command(resume={"answers": {ask["questions"][0]["ref"]: "submit"}}))
    assert review["kind"] == "approve_submit" and review["submit_label"] == "Continue"
    assert "Sent count 1" not in page.texts  # still nothing until the user approves
    await run(mcp, upload_root, profile, saver, Command(resume={"approve": True, "nonce": review["nonce"]}))
    assert page.texts.count("Sent count 1") == 1


async def test_r1_a_next_that_does_not_move_is_pressed_once_then_asked(profile, upload_root):
    page = one_page(El("button", "Next", "e4", on_click=lambda p: None), button_report("Next", "button"))
    mcp = FakeMcp(page, harness=True)
    _, ask = await run_past_next(mcp, upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert sum(1 for c in mcp.calls if c[0] == "browser_click") == 1
    assert ask["questions"][0]["outcome"] == "confirm_next" and "didn't move" in ask["questions"][0]["reason"]


async def test_r1_a_next_that_submits_anyway_stops_the_run(profile, upload_root):
    def submits(page):
        page.recorded.append({"type": "submit", "role": "form", "label": "", "path": "/apply", "t": 1})

    page = one_page(El("button", "Next", "e4", on_click=submits), button_report("Next", "button"))
    mcp = FakeMcp(page, harness=True)
    result, ask = await run_past_next(mcp, upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert ask is None and result["status"] == "submitted_unconfirmed"
    assert result["events"][-1]["kind"] == "unexpected_submission"
    assert sum(1 for c in mcp.calls if c[0] == "browser_click") == 1


@pytest.mark.parametrize("question, answer, source, ok", [
    ("Do you know Java?", "I know Java.", "Built REST services in JavaScript at Acme.", False),   # substring
    ("Do you use Docker?", "I use Docker daily.", "Built REST services in Java at Acme.", False),  # question only
    ("Java experience?", "I have 3 years of Java experience.", "Three years of Java at Acme.", True),
    ("Team size?", "I led 5 engineers.", "Led the team for 5 years at Acme.", False),            # unit differs
    ("Impact?", "Reduced latency by 30%.", "Reduced latency by 30% at Acme.", True),
    ("Python?", "I have 2 years of Python.", "Two years of Java. Python scripts.", False),         # subject differs
])
def test_r11_variations(question, answer, source, ok):
    from types import SimpleNamespace

    from app.llm.grounding import check_grounding

    report = check_grounding(answer, [{"text": answer, "evidence_ids": [1]}],
                             {1: SimpleNamespace(text=source, section="")}, question=question)
    assert report.ok is ok, report.problems


async def test_r11_generated_answers_wait_for_the_users_confirmation(pg, profile, upload_root):
    """A draft that passes the grounding filter is shown, not typed."""
    import json as _json

    from app.llm.client import ScriptedLlm
    from app.rag.embed import HashingEmbedder
    from app.rag.store import ingest_document
    from app.workflow.application_graph import Services
    from tests.docs_fixtures import RESUME_LINES, write_pdf

    pdf = write_pdf(upload_root / "r.pdf", RESUME_LINES)
    ingest_document(pg, pdf, kind="resume", title="Backend resume", store_root=upload_root / "store",
                    embedder=HashingEmbedder())
    chunk = pg.execute("SELECT id FROM chunks WHERE text LIKE '%%Kafka%%'").fetchone()["id"]
    text = pg.execute("SELECT text FROM chunks WHERE id = %s", (chunk,)).fetchone()["text"]
    claim = "I built " + text.split("\n")[0].split(":")[0].strip() + "."
    llm = ScriptedLlm({"generate_answer": [_json.dumps({"answer": claim, "claims": [{"text": claim,
                                                                                  "evidence_ids": [chunk]}]})]})
    page = FakePage(url=URL, title="t", elements=[El("textbox", "Why do you want this job?", "e2", required=True),
                                                  El("button", "Submit application", "e3")])
    mcp, saver = FakeMcp(page), InMemorySaver()
    graph = build_application_graph(await gateway_for(mcp, upload_root), profile, saver,
                                    Services(llm=llm, conn=pg, embedder=HashingEmbedder()))
    result = await graph.ainvoke({"task_id": "t", "url": URL}, cfg("t"))
    q = result["__interrupt__"][0].value["questions"][0]
    assert q["outcome"] in {"confirm_generated", "needs_generation"}
    assert not page.find("e2").value



def react_select(label: str, options: list[str], base: int, *, starred=True, slow_rounds: int = 0) -> tuple[El, El, El]:
    """A react-select-like widget: the input stays empty and the choice shows in a sibling.

    slow_rounds: how many snapshots after opening before the options appear (a slow menu).
    """
    shown = El("generic", "", f"e{base + 1}", value="Select...")
    combo = El("combobox", label, f"e{base + 2}")
    box = El("generic", "", f"e{base + 3}", children=[shown, combo])
    outer = El("generic", "", f"e{base}", children=[El("generic", "", f"e{base + 4}", value=label + ("*" if starred else "")), box])
    state = {"waits": 0}

    def choose(option):
        def pick(page):
            shown.value, combo.value = option, None
            box.children = [shown, combo]
        return pick

    def menu():
        return El("listbox", "", f"e{base + 5}", children=[El("option", o, f"e{base + 6 + i}", on_click=choose(o))
                                                           for i, o in enumerate(options)])

    def open_(page):
        state["waits"] = slow_rounds
        if not slow_rounds:
            box.children = [shown, combo, menu()]

    combo.on_click = open_
    outer.slow = (state, box, shown, combo, menu)  # for slow menus: see SlowMenuMcp
    return outer, combo, shown


class SlowMenuMcp(FakeMcp):
    """Options appear only after a few snapshots, like a menu that loads over the network."""

    async def call(self, name, arguments):
        if name == "browser_snapshot":
            for el in self.page.all():
                slow = getattr(el, "slow", None)
                if slow:
                    state, box, shown, combo, menu = slow
                    if state["waits"] > 0:
                        state["waits"] -= 1
                        if state["waits"] == 0:
                            box.children = [shown, combo, menu()]
        return await super().call(name, arguments)


async def test_r10_custom_dropdown_change_after_review_voids_the_approval(profile, upload_root):
    profile = with_city(profile)
    outer, combo, shown = react_select("Location", ["Pune", "Patna"], 10)
    page = FakePage(url=URL, title="t", elements=[El("textbox", "Full Name", "e2", required=True), outer,
                                                  El("button", "Submit application", "e40", on_click=lambda p: p.texts.append("Sent count 1"))])
    mcp, saver = FakeMcp(page), InMemorySaver()
    _, ask = await run(mcp, upload_root, profile, saver, {"task_id": "t", "url": URL})
    assert ask["kind"] == "approve_submit" and shown.value == "Pune"
    shown.value = "Patna"  # the page changes the choice after review
    result, again = await run(mcp, upload_root, profile, saver, Command(resume={"approve": True, "nonce": ask["nonce"]}))
    assert "Sent count 1" not in page.texts
    assert "changed_since_review" in [e["kind"] for e in result["events"]]
    assert shown.value == "Pune" and again["kind"] == "approve_submit"  # re-picked, then a fresh review


async def test_r10_attached_file_change_after_review_voids_the_approval(profile, upload_root):
    inventory = [{"tag": "input", "type": "file", "id": "f", "name": "", "autocomplete": "", "label": "Resume",
                  "role": "button", "required": False, "disabled": False, "files": ["My Resume.pdf"]}]
    page = FakePage(url=URL, title="t", inventory=inventory, elements=[
        El("textbox", "Full Name", "e2", required=True), El("button", "Resume", "e3"),
        El("button", "Submit application", "e4", on_click=lambda p: p.texts.append("Sent count 1"))])
    mcp, saver = FakeMcp(page, harness=True), InMemorySaver()
    _, ask = await run(mcp, upload_root, profile, saver, {"task_id": "t", "url": URL})
    assert ask["kind"] == "approve_submit"
    inventory[0]["files"] = ["someone_else.pdf"]
    await run(mcp, upload_root, profile, saver, Command(resume={"approve": True, "nonce": ask["nonce"]}))
    assert "Sent count 1" not in page.texts


def test_r10_digest_sees_display_values_and_files():
    from app.browser.gateway import review_digest
    from app.browser.snapshot import parse_tool_response

    outer, _, shown = react_select("Location", ["Pune"], 10)
    page = FakePage(url=URL, title="t", elements=[outer])
    shown.value = "Pune"
    a = review_digest(parse_tool_response(page.render()), None, ["a.pdf"])
    shown.value = "Patna"
    b = review_digest(parse_tool_response(page.render()), None, ["a.pdf"])
    shown.value = "Pune"
    c = review_digest(parse_tool_response(page.render()), None, ["b.pdf"])
    assert len({a, b, c}) == 3



@pytest.mark.parametrize("heading, filled", [
    ("Emergency contact", False),    # r6 itself
    ("References", False),           # variation: another person's section
    ("Your details", True),          # variation: a later heading hands the section back to the applicant
    ("Java Developer at Acme", True),  # variation: a job-title heading is not "unknown"
])
async def test_r6_heading_only_sections(profile, upload_root, heading, filled):
    from app.forms.engine import fill_known_fields

    page = FakePage(url=URL, title="t", heading=None, elements=[
        El("textbox", "Email", "e2"), El("heading", heading, "e3", level=3),
        El("textbox", "Name", "e4"), El("textbox", "Phone number", "e5"), El("button", "Submit application", "e6")])
    gw = await gateway_for(FakeMcp(page), upload_root)
    await gw.navigate(URL)
    await fill_known_fields(gw, profile)
    assert page.find("e2").value == "candidate@example.com"
    assert bool(page.find("e4").value) is filled and bool(page.find("e5").value) is filled


async def test_r6_a_later_applicant_heading_ends_the_other_persons_section(profile, upload_root):
    from app.forms.engine import fill_known_fields

    page = FakePage(url=URL, title="t", heading=None, elements=[
        El("heading", "Emergency contact", "e2", level=3), El("textbox", "Name", "e3"),
        El("heading", "About you", "e4", level=3), El("textbox", "Email", "e5")])
    gw = await gateway_for(FakeMcp(page), upload_root)
    await gw.navigate(URL)
    await fill_known_fields(gw, profile)
    assert not page.find("e3").value and page.find("e5").value == "candidate@example.com"



def two_steps(step1: list[El], step2: list[El], h1="Step 1", h2="Step 2", url2="http://127.0.0.1:8765/apply/2"):
    """A real navigation between steps: new URL, new heading, and refs that start again at e2."""
    def sent(page):
        page.texts.append("Sent count 1")

    page = FakePage(url=URL, title="t", heading=h1, elements=[])

    def go(p):
        p.url, p.heading = url2, h2
        p.elements = [*step2, El("button", "Submit application", "e9", on_click=sent)]
        p.controls = []

    page.elements = [*step1, El("button", "Next", "e9", on_click=go)]
    page.controls = [button_report("Next", "button")]
    return page


async def test_r5_same_label_on_the_next_step_is_asked_again(profile, upload_root):
    page = two_steps([El("textbox", "Reason for leaving", "e2", required=True)],
                     [El("textbox", "Reason for leaving", "e2", required=True)], "Current job", "Previous job")
    mcp, saver = FakeMcp(page, harness=True), InMemorySaver()
    _, ask = await run_past_next(mcp, upload_root, profile, saver, {"task_id": "t", "url": URL})
    _, ask = await run_past_next(mcp, upload_root, profile, saver, Command(resume={"answers": {"e2": "Looking for growth"}}))
    assert ask["kind"] == "needs_input" and ask["questions"][0]["label"] == "Reason for leaving"
    assert not page.find("e2").value  # step 2's field is still empty


async def test_r5_an_answer_never_moves_to_another_question_with_the_same_ref(profile, upload_root):
    """Refs restart on a new page: step 2's e2 is a different question from step 1's e2."""
    page = two_steps([El("textbox", "Favourite framework", "e2", required=True)],
                     [El("textbox", "Least favourite framework", "e2", required=True)])
    mcp, saver = FakeMcp(page, harness=True), InMemorySaver()
    await run_past_next(mcp, upload_root, profile, saver, {"task_id": "t", "url": URL})
    _, ask = await run_past_next(mcp, upload_root, profile, saver, Command(resume={"answers": {"e2": "Spring"}}))
    assert page.find("e2").value != "Spring"
    assert ask["questions"][0]["label"] == "Least favourite framework"


async def test_r5_values_from_both_steps_survive_when_refs_repeat(profile, upload_root):
    """r2 regression: step 2 reuses ref e2; step 1's value must still be in the review."""
    page = two_steps([El("textbox", "Full Name", "e2", required=True)],
                     [El("textbox", "Email", "e2", required=True)])
    _, ask = await run_past_next(FakeMcp(page, harness=True), upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert ask["kind"] == "approve_submit"
    assert {f["value"] for f in ask["filled"]} >= {"Demo Candidate", "candidate@example.com"}



async def test_r3_optional_fields_left_empty_on_step_1_are_in_the_final_review(profile, upload_root):
    page = two_steps([El("textbox", "Full Name", "e2", required=True), El("textbox", "Portfolio notes", "e3")],
                     [El("textbox", "Email", "e2", required=True)])
    _, ask = await run_past_next(FakeMcp(page, harness=True), upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert ask["kind"] == "approve_submit"
    assert [e["label"] for e in ask["empty"]] == ["Portfolio notes"]


async def test_r3_values_already_on_earlier_steps_are_in_the_final_review(profile, upload_root):
    page = two_steps([El("textbox", "Full Name", "e2", required=True), El("textbox", "Referral code", "e3", value="ACME42")],
                     [El("textbox", "Email", "e2", required=True), El("textbox", "Twitter handle", "e3")])
    _, ask = await run_past_next(FakeMcp(page, harness=True), upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert {e["label"] for e in ask["on_page"]} >= {"Referral code"}
    assert {e["label"] for e in ask["empty"]} == {"Twitter handle"}
    assert len({e["step"] for e in ask["on_page"] + ask["empty"]}) == 2  # each entry says which step it was on


def _fields(page: FakePage):
    from app.browser.snapshot import parse_tool_response

    return {f.label: f for f in parse_tool_response(page.render()).form_fields()}


def test_r7b_star_beside_a_nested_dropdown_marks_it_required():
    outer, _, _ = react_select("Do you require visa sponsorship?", ["Yes", "No"], 10)
    assert _fields(FakePage(url=URL, title="t", elements=[outer]))["Do you require visa sponsorship?"].required


def test_r7b_star_three_levels_up_and_required_word_count():
    combo = El("combobox", "Notice period", "e5")
    deep = El("generic", "", "e2", children=[El("generic", "", "e3", value="Notice period (required)"),
                                             El("generic", "", "e4", children=[El("generic", "", "e6", children=[combo])])])
    assert _fields(FakePage(url=URL, title="t", elements=[deep]))["Notice period"].required


def test_r7b_a_neighbours_star_is_not_borrowed():
    a = El("generic", "", "e2", children=[El("generic", "", "e3", value="Phone*"),
                                          El("generic", "", "e4", children=[El("combobox", "Location", "e5")])])
    assert not _fields(FakePage(url=URL, title="t", elements=[a]))["Location"].required


async def test_r7b_starred_nested_dropdown_without_an_answer_is_asked(profile, upload_root):
    outer, _, _ = react_select("Do you require visa sponsorship?", ["Yes", "No"], 10)
    page = FakePage(url=URL, title="t", elements=[El("textbox", "Full Name", "e2", required=True), outer,
                                                  El("button", "Submit application", "e40")])
    _, ask = await run(FakeMcp(page), upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert ask["kind"] == "needs_input"
    assert [q["label"] for q in ask["questions"]] == ["Do you require visa sponsorship?"]



async def test_r7_a_dropdown_the_user_set_in_the_browser_counts_as_answered(profile, upload_root):
    outer, _, shown = react_select("Do you require visa sponsorship?", ["Yes", "No"], 10)
    page = FakePage(url=URL, title="t", elements=[El("textbox", "Full Name", "e2", required=True), outer,
                                                  El("button", "Submit application", "e40")])
    mcp, saver = FakeMcp(page), InMemorySaver()
    _, ask = await run(mcp, upload_root, profile, saver, {"task_id": "t", "url": URL})
    assert ask["kind"] == "needs_input"
    shown.value = "No"  # the user picks it in the browser
    _, ask = await run(mcp, upload_root, profile, saver, Command(resume={"answers": {}, "note": "done in browser"}))
    assert ask["kind"] == "approve_submit"
    shown_values = {e["label"]: e["value"] for e in ask["on_page"]}
    assert shown_values["Do you require visa sponsorship?"] == "No"  # the review shows what the user picked


@pytest.mark.parametrize("placeholder", ["Select an option", "Choose...", "Please select"])
async def test_r7_a_placeholder_is_not_an_answer(profile, upload_root, placeholder):
    outer, _, shown = react_select("Do you require visa sponsorship?", ["Yes", "No"], 10)
    shown.value = placeholder
    page = FakePage(url=URL, title="t", elements=[El("textbox", "Full Name", "e2", required=True), outer,
                                                  El("button", "Submit application", "e40")])
    _, ask = await run(FakeMcp(page), upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert ask["kind"] == "needs_input"



async def test_r8_options_that_load_slowly_are_waited_for(profile, upload_root):
    profile = with_city(profile)
    outer, _, shown = react_select("Location", ["Pune", "Patna"], 10, slow_rounds=3)
    page = FakePage(url=URL, title="t", elements=[El("textbox", "Full Name", "e2", required=True), outer,
                                                  El("button", "Submit application", "e40")])
    _, ask = await run(SlowMenuMcp(page), upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert ask["kind"] == "approve_submit" and shown.value == "Pune"


async def test_r8_a_menu_that_never_loads_is_given_up_on_and_asked(profile, upload_root, monkeypatch):
    import time

    from app.forms import engine

    monkeypatch.setattr(engine, "OPTION_WAIT_SECONDS", 0.6)
    profile = with_city(profile)
    outer, combo, shown = react_select("Location", ["Pune"], 10, slow_rounds=10_000)
    page = FakePage(url=URL, title="t", elements=[El("textbox", "Full Name", "e2", required=True), outer,
                                                  El("button", "Submit application", "e40")])
    started = time.monotonic()
    _, ask = await run(SlowMenuMcp(page), upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert time.monotonic() - started < 5
    assert ask["kind"] == "needs_input" and ask["questions"][0]["label"] == "Location"
    assert shown.value == "Select..." and not combo.value  # typed text cleared


async def test_r8_options_that_arrive_but_do_not_match_are_not_guessed(profile, upload_root):
    profile = with_city(profile)
    outer, _, shown = react_select("Location", ["Patna", "Mumbai"], 10, slow_rounds=2)
    page = FakePage(url=URL, title="t", elements=[El("textbox", "Full Name", "e2", required=True), outer,
                                                  El("button", "Submit application", "e40")])
    _, ask = await run(SlowMenuMcp(page), upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert ask["kind"] == "needs_input" and shown.value == "Select..."



def sends(text):
    return lambda page: page.texts.append(text)


async def test_r9_footer_newsletter_neither_hides_submit_nor_gets_the_email(profile, upload_root):
    page = FakePage(url=URL, title="t", elements=[
        El("textbox", "Full Name", "e2", required=True), El("textbox", "Email", "e3", required=True),
        El("button", "Submit application", "e4", on_click=sends("Sent count 1")),
        El("contentinfo", "", "e5", children=[El("textbox", "Email", "e6"), El("button", "Subscribe", "e7")])])
    _, ask = await run(FakeMcp(page), upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert ask["kind"] == "approve_submit" and ask["submit_label"] == "Submit application"
    assert not page.find("e6").value  # the footer's email box is not the application's
    assert any("outside the application" in e["reason"] for e in ask["empty"])


async def test_r9_a_second_form_below_does_not_steal_the_submit(profile, upload_root):
    """No landmark, no harness: a feedback form after the application form."""
    page = FakePage(url=URL, title="t", elements=[
        El("textbox", "Full Name", "e2", required=True), El("textbox", "Email", "e3", required=True),
        El("button", "Submit application", "e4"), El("textbox", "Comments", "e5"),
        El("button", "Submit feedback", "e6")])
    _, ask = await run(FakeMcp(page), upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert ask["kind"] == "approve_submit" and ask["submit_label"] == "Submit application"


async def test_r9_harness_form_membership_decides_between_two_submits(profile, upload_root):
    page = FakePage(url=URL, title="t", inventory=[
        {"tag": "input", "type": "text", "id": "n", "name": "", "autocomplete": "", "label": "Full Name", "role": "textbox",
         "required": True, "disabled": False, "form": 0},
        {"tag": "input", "type": "email", "id": "e", "name": "", "autocomplete": "", "label": "Email", "role": "textbox",
         "required": True, "disabled": False, "form": 0}],
        elements=[El("textbox", "Full Name", "e2", required=True), El("textbox", "Email", "e3", required=True),
                  El("button", "Submit", "e6"), El("button", "Submit application", "e4")])
    page.controls = [dict(button_report("Submit", "submit"), form=1), dict(button_report("Submit application", "submit"), form=0)]
    _, ask = await run(FakeMcp(page, harness=True), upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert ask["submit_label"] == "Submit application"


# --- Next round, section 1: a type=button whose script submits ---------------------------------

@pytest.mark.parametrize("label, report", [
    ("Continue", button_report("Continue", "button", handlers="submits")),   # addEventListener -> form.submit()
    ("Next", button_report("Next", "button", handlers="unknown")),          # handler calls a named function
    ("Proceed", {"tag": "button", "type": "button", "label": "Proceed",     # report from an older harness
                 "in_form": True, "inline_submit": False}),
    ("Save and continue", button_report("Save and continue", "reset", handlers="submits")),
])
async def test_s1_a_type_button_whose_script_may_submit_is_never_pressed(profile, upload_root, label, report):
    page = one_page(El("button", label, "e4"), report)
    mcp = FakeMcp(page, harness=True)
    _, ask = await run(mcp, upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    assert not any(c[0] == "browser_click" for c in mcp.calls)
    assert "Sent count 1" not in page.texts
    assert ask["kind"] == "needs_input" and ask["questions"][0]["outcome"] == "confirm_next"


def test_s1_handlers_in_the_report_decide_cannot_submit():
    from app.browser.observer import parse_console
    reports = [button_report(f"b{i}", "button", handlers=h) for i, h in enumerate(["none", "safe", "submits", "unknown", "bogus"])]
    ev = parse_console('[INFO] [AJA-FIELDS] ' + json.dumps({"path": "/", "fields": [], "controls": reports}) + " @ :1")
    assert [c.cannot_submit for c in ev.controls] == [True, True, False, False, False]
    assert ev.controls[4].handlers == "unknown"


# --- Round 4, s2: ask once per site and step; the harness only blocks; the send barrier -----------


def next_page(on_click=None, report=None, *, submit_after=True) -> FakePage:
    """Step 1 with a Next button; Next shows step 2, which has the submit."""
    def sent(page):
        if page.send():
            page.texts.append("Sent count 1")

    step2 = [El("textbox", "Email", "e5", required=True), El("button", "Submit application", "e6", on_click=sent)]

    def go(p):
        p.elements = step2 if submit_after else []

    page = FakePage(url=URL, title="t", heading="Apply", elements=[
        El("textbox", "Full Name", "e2", required=True), El("button", "Continue", "e3", on_click=on_click or go)])
    page.controls = [report or button_report("Continue", "button", handlers="safe")]
    return page


async def test_s2_first_continue_on_a_site_is_asked_even_when_the_helper_calls_it_safe(profile, upload_root):
    page = next_page()
    mcp = FakeMcp(page, harness=True)
    _, ask = await run(mcp, upload_root, profile, InMemorySaver(), {"task_id": "t", "url": URL})
    q = first_time_next(ask)
    assert q and q["options"] == ["next", "submit"] and "127.0.0.1" in q["reason"]
    assert not any(c[0] == "browser_click" for c in mcp.calls)


async def test_s2_after_next_the_barrier_is_armed_before_the_click(profile, upload_root):
    page = next_page()
    mcp, saver = FakeMcp(page, harness=True), InMemorySaver()
    _, ask = await run(mcp, upload_root, profile, saver, {"task_id": "t", "url": URL})
    _, ask = await run(mcp, upload_root, profile, saver, Command(resume={"answers": {ask["questions"][0]["ref"]: "next"}}))
    assert ask["kind"] == "approve_submit"
    names = [(c[0], c[1].get("key")) for c in mcp.calls if c[0] in {"browser_press_key", "browser_click"}]
    assert names.index(("browser_press_key", "ScrollLock")) < names.index(("browser_click", None))
    # One-page form: still armed on the review; the approved submit releases it first, then sends.
    await run(mcp, upload_root, profile, saver, Command(resume={"approve": True, "nonce": ask["nonce"]}))
    assert names[-1] != ("browser_press_key", "Pause")
    tail = [(c[0], c[1].get("key")) for c in mcp.calls if c[0] in {"browser_press_key", "browser_click"}][-2:]
    assert tail == [("browser_press_key", "Pause"), ("browser_click", None)] and "Sent count 1" in page.texts


async def test_s2_the_answer_is_remembered_for_the_site_and_step(pg, profile, upload_root):
    async def once(task):
        page = next_page()
        mcp, saver = FakeMcp(page, harness=True), InMemorySaver()
        graph = build_application_graph(await gateway_for(mcp, upload_root), profile, saver, Services(conn=pg))
        result = await graph.ainvoke({"task_id": task, "url": URL}, cfg(task))
        ask = result["__interrupt__"][0].value
        if first_time_next(ask):
            result = await graph.ainvoke(Command(resume={"answers": {ask["questions"][0]["ref"]: "next"}}), cfg(task))
            ask = result["__interrupt__"][0].value
        return ask, mcp

    ask, _ = await once("a")
    assert ask["kind"] == "approve_submit"
    ask, mcp = await once("b")  # another application on the same site: not asked again
    assert ask["kind"] == "approve_submit"
    assert ("browser_press_key", {"key": "ScrollLock"}) in mcp.calls


@pytest.mark.parametrize("report, why", [
    (button_report("Continue", "button", handlers="submits"), "can submit"),   # the helper sees a send
    (button_report("Continue", "submit"), "can submit"),                       # a submit button in the form
    (button_report("Continue", "", handlers="none"), "can submit"),            # a <button> with no type
])
async def test_s2_the_helper_can_block_an_approved_press(pg, profile, upload_root, report, why):
    from app.browser import steps

    steps.approve(pg, *steps.step_of(URL, "Apply", "Continue"))
    page = next_page(report=report)
    mcp = FakeMcp(page, harness=True)
    graph = build_application_graph(await gateway_for(mcp, upload_root), profile, InMemorySaver(), Services(conn=pg))
    ask = (await graph.ainvoke({"task_id": "t", "url": URL}, cfg("t")))["__interrupt__"][0].value
    assert ask["questions"][0]["outcome"] == "confirm_next" and why in ask["questions"][0]["reason"]
    assert not any(c[0] == "browser_click" for c in mcp.calls)


async def test_s2_without_the_helper_an_approved_press_is_still_asked(pg, profile, upload_root):
    from app.browser import steps

    steps.approve(pg, *steps.step_of(URL, "Apply", "Continue"))
    mcp = FakeMcp(next_page(), harness=False)
    graph = build_application_graph(await gateway_for(mcp, upload_root), profile, InMemorySaver(), Services(conn=pg))
    ask = (await graph.ainvoke({"task_id": "t", "url": URL}, cfg("t")))["__interrupt__"][0].value
    assert "isn't running" in ask["questions"][0]["reason"]


async def test_s2_a_send_stopped_by_the_barrier_is_told_and_the_approval_forgotten(pg, profile, upload_root):
    from app.browser import steps

    def sends(page):  # "show the next part", watched by code that submits (round 4's observer case)
        if page.send("form.submit()"):
            page.texts.append("Sent count 1")

    host, step = steps.step_of(URL, "Apply", "Continue")
    steps.approve(pg, host, step)
    page = next_page(on_click=sends)
    mcp = FakeMcp(page, harness=True)
    graph = build_application_graph(await gateway_for(mcp, upload_root), profile, InMemorySaver(), Services(conn=pg))
    result = await graph.ainvoke({"task_id": "t", "url": URL}, cfg("t"))
    ask = result["__interrupt__"][0].value
    assert "Sent count 1" not in page.texts
    assert "tried to send (form.submit())" in ask["questions"][0]["reason"] and "yourself" in ask["questions"][0]["reason"]
    assert not steps.is_approved(pg, host, step)
    assert "send_blocked" in [e["kind"] for e in result["events"]]
    assert not page.armed  # released so the user can act in the browser


async def test_s2_no_press_when_the_barrier_does_not_answer(profile, upload_root):
    class NoKeys(FakeMcp):
        async def list_tools(self):
            return [t for t in await super().list_tools() if t.name != "browser_press_key"]

    page = next_page()
    mcp, saver = NoKeys(page, harness=True), InMemorySaver()
    _, ask = await run(mcp, upload_root, profile, saver, {"task_id": "t", "url": URL})
    _, ask = await run(mcp, upload_root, profile, saver, Command(resume={"answers": {ask["questions"][0]["ref"]: "next"}}))
    assert not any(c[0] == "browser_click" for c in mcp.calls)
    assert "didn't confirm" in ask["questions"][0]["reason"]
