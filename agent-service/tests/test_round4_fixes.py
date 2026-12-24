"""Round 4, s3 to s5 and the small items, on the fake browser (the gates themselves need real Chromium)."""

from __future__ import annotations

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.browser.gateway import BrowserGateway, GatewayConfig
from app.forms.planner import Outcome, build_plan  # noqa: F401
from app.profile.models import CandidateFact, CandidateProfile, FactKey, FactStatus
from app.workflow.application_graph import build_application_graph
from tests.fakes import El, FakeMcp, FakePage
from tests.test_review_fixes import URL, cfg

RESUME = "Demo.pdf"


def resume_page() -> FakePage:
    def sent(page):
        page.texts.append("Thank you for applying")

    return FakePage(url=URL, title="t", heading="Engineer", elements=[
        El("textbox", "Full Name", "e2", required=True), El("button", "Resume", "e3"),
        El("button", "Submit application", "e9", on_click=sent)],
        inventory=[{"tag": "input", "type": "text", "label": "Full Name", "role": "textbox"},
                   {"tag": "input", "type": "file", "label": "Resume", "role": "button", "accept": ".pdf"}])


async def graph_on(mcp, upload_root, profile, saver):
    gw = BrowserGateway(mcp, GatewayConfig(frozenset({"127.0.0.1"}), upload_root, frozenset({".pdf"}), 10**6))
    await gw.connect()
    return build_application_graph(gw, profile, saver)


def start(upload_root):
    stored = upload_root / "stored.pdf"
    stored.write_bytes(b"%PDF-1.4\n%synthetic\n")
    return {"task_id": "t", "url": URL, "resume_path": str(stored), "resume_label": "Main resume",
            "resume_filename": RESUME}


def uploads(mcp):
    return sum(1 for c in mcp.calls if c[0] == "browser_file_upload")


# --------------------------------------------------------------------------- s3


async def test_s3_after_a_restart_the_resume_is_attached_again_and_reviewed_again(profile, upload_root):
    saver = InMemorySaver()
    first = FakeMcp(resume_page(), harness=True)
    graph = await graph_on(first, upload_root, profile, saver)
    review = (await graph.ainvoke(start(upload_root), cfg("t")))["__interrupt__"][0].value
    assert review["resume"]["file"] == RESUME and uploads(first) == 1
    # Restart: a new browser on a blank page; the form, when reopened, has no file.
    second = FakeMcp(FakePage(url="about:blank", title="", heading=None, elements=[]),
                     pages={URL: resume_page()}, harness=True)
    graph = await graph_on(second, upload_root, profile, saver)
    review = (await graph.ainvoke(Command(resume={"approve": True, "nonce": review["nonce"]}), cfg("t")))
    review = review["__interrupt__"][0].value
    assert review["kind"] == "approve_submit" and uploads(second) == 1
    assert review["resume"]["file"] == RESUME and "Thank you for applying" not in second.page.texts


async def test_s3_a_re_rendered_form_that_dropped_the_file_gets_it_again(profile, upload_root):
    saver = InMemorySaver()
    page = resume_page()
    page.elements.insert(1, El("textbox", "Favourite framework", "e4", required=True))
    mcp = FakeMcp(page, harness=True)
    graph = await graph_on(mcp, upload_root, profile, saver)
    ask = (await graph.ainvoke(start(upload_root), cfg("t")))["__interrupt__"][0].value
    assert ask["kind"] == "needs_input" and uploads(mcp) == 1
    page.inventory[1]["files"] = []  # the page re-rendered and lost the chosen file
    review = (await graph.ainvoke(Command(resume={"answers": {"e4": "Spring"}}), cfg("t")))["__interrupt__"][0].value
    assert uploads(mcp) == 2 and review["resume"]["file"] == RESUME


async def test_s3_the_review_says_what_the_page_shows_not_what_was_remembered(profile, upload_root):
    """If the file can't be attached again, the review says so instead of naming it."""
    saver = InMemorySaver()
    mcp = FakeMcp(resume_page(), harness=True)
    graph = await graph_on(mcp, upload_root, profile, saver)
    review = (await graph.ainvoke(start(upload_root), cfg("t")))["__interrupt__"][0].value

    class NoUpload(FakeMcp):
        async def call(self, name, arguments):
            if name == "browser_file_upload":
                self.calls.append((name, arguments))
                return "### Result\nFiles uploaded"  # says so, but the page shows nothing
            return await super().call(name, arguments)

    second = NoUpload(FakePage(url="about:blank", title="", heading=None, elements=[]), pages={URL: resume_page()},
                      harness=True)
    graph = await graph_on(second, upload_root, profile, saver)
    ask = (await graph.ainvoke(Command(resume={"approve": True, "nonce": review["nonce"]}), cfg("t")))
    ask = ask["__interrupt__"][0].value
    assert ask["kind"] == "needs_input" and any(q["outcome"] == "upload" for q in ask["questions"])


@pytest.mark.parametrize(("hidden", "times"), [(False, 1), (True, 3)])
async def test_a_box_that_holds_the_resume_is_only_proof_where_the_form_itself_sends_it(profile, upload_root, monkeypatch, hidden, times):
    """Behind Greenhouse's button is an invisible box. It can hold a file that the page never took, and the page sends what it took."""
    monkeypatch.setattr("app.workflow.application_graph.ATTACH_PAUSE", 0.01)
    monkeypatch.setattr("app.workflow.application_graph.ATTACH_LOOK_EVERY", 0.01)
    page = resume_page()
    page.inventory[1]["hidden"] = hidden
    mcp = FakeMcp(page, harness=True)
    graph = await graph_on(mcp, upload_root, profile, InMemorySaver())
    review = (await graph.ainvoke(start(upload_root), cfg("t")))["__interrupt__"][0].value
    assert review["kind"] == "approve_submit" and review["resume"]["file"] == RESUME and uploads(mcp) == times
    assert any("doesn't show its name" in n for n in review["notes"]) is hidden, review["notes"]


# --------------------------------------------------------------------------- s4


class NumberBoxMcp(FakeMcp):
    """A page whose number box refuses text, the way Playwright reports it (escape codes and all)."""

    async def call(self, name, arguments):
        if name == "browser_fill_form":
            for f in arguments["fields"]:
                el = self.page.find(f[self.target_key])
                if el is not None and el.role == "spinbutton" and not f["value"].lstrip("-").replace(".", "").isdigit():
                    self.calls.append((name, arguments))
                    return ("### Error\nError: locator.fill: Error: \x1b[31mCannot type text into input[type=number]"
                            "\x1b[39m\nCall log:\n  - waiting for locator('#d')")
        return await super().call(name, arguments)


def without_notice(profile: CandidateProfile) -> CandidateProfile:
    """The synthetic profile with no notice period, so the form has to ask."""
    return CandidateProfile.from_facts([f for f in profile.facts.values() if f.key != FactKey.NOTICE_PERIOD_DAYS])


def notice_page() -> FakePage:
    return FakePage(url=URL, title="t", heading="Engineer", elements=[
        El("textbox", "Full Name", "e2", required=True), El("spinbutton", "Notice Period (in days)", "e3", required=True),
        El("button", "Submit application", "e9")])


@pytest.mark.parametrize("typed, expected", [("60 days", "60"), ("60", "60"), ("about 45 days", "45"), ("1,5", "1.5")])
async def test_s4_a_number_box_gets_the_number_from_the_answer(profile, upload_root, typed, expected):
    page = notice_page()
    graph = await graph_on(NumberBoxMcp(page), upload_root, without_notice(profile), InMemorySaver())
    ask = (await graph.ainvoke({"task_id": "t", "url": URL}, cfg("t")))["__interrupt__"][0].value
    ref = next(q["ref"] for q in ask["questions"] if q["label"].startswith("Notice"))
    review = (await graph.ainvoke(Command(resume={"answers": {ref: typed}}), cfg("t")))["__interrupt__"][0].value
    assert review["kind"] == "approve_submit"
    assert next(f["value"] for f in review["filled"] if f["label"].startswith("Notice")) == expected
    assert page.find("e3").value == expected


@pytest.mark.parametrize("typed", ["30 to 60 days", "two months"])
async def test_s4_an_answer_without_one_number_is_asked_again_in_plain_words(profile, upload_root, typed):
    graph = await graph_on(NumberBoxMcp(notice_page()), upload_root, without_notice(profile), InMemorySaver())
    ask = (await graph.ainvoke({"task_id": "t", "url": URL}, cfg("t")))["__interrupt__"][0].value
    ref = next(q["ref"] for q in ask["questions"] if q["label"].startswith("Notice"))
    ask = (await graph.ainvoke(Command(resume={"answers": {ref: typed}}), cfg("t")))["__interrupt__"][0].value
    reason = next(q["reason"] for q in ask["questions"] if q["label"].startswith("Notice"))
    assert "only takes a number" in reason and "\x1b" not in reason and "Call log" not in reason


def test_s4_a_page_refusal_is_put_in_plain_words():
    from app.forms.engine import plain_refusal

    raw = "Error: \x1b[31mCannot type text into input[type=number]\x1b[39m\nCall log:\n  - waiting for locator"
    assert plain_refusal(raw, "60 days") == "the page refused '60 days': the box only takes a number"
    assert plain_refusal("Error: Malformed value", "31/02") == "the page refused '31/02': the page didn't accept this format"
    assert plain_refusal("something odd \x1b[2m happened", "x") == "the page refused 'x'"


# --------------------------------------------------------------------------- s5


def consent_page() -> FakePage:
    return FakePage(url=URL, title="t", heading="Engineer", elements=[
        El("textbox", "Full Name", "e2", required=True), El("spinbutton", "Notice Period (in days)", "e3", required=True),
        El("checkbox", "I agree to the privacy notice", "e4", required=True),
        El("button", "Submit application", "e9")])


def open_page():
    """The same form with a box that nothing the app knows can fill."""
    page = consent_page()
    page.elements.insert(-1, El("textbox", "Name of your first school", "e5", required=True))
    return page


async def test_s5_edits_and_a_restart_do_not_use_up_the_run(profile, upload_root):
    saver = InMemorySaver()
    page = consent_page()
    graph = await graph_on(FakeMcp(page), upload_root, without_notice(profile), saver)
    ask = (await graph.ainvoke({"task_id": "t", "url": URL}, cfg("t")))["__interrupt__"][0].value
    page.find("e4").checked = True  # the user ticks it in the agent's browser
    for days in ("30", "45", "60"):  # the answer, then two changes from the review screen
        ask = (await graph.ainvoke(Command(resume={"answers": {"e3": days}}), cfg("t")))["__interrupt__"][0].value
        assert ask["kind"] == "approve_submit"
    # Restart: the page comes back fresh, so the tick is gone and has to be agreed to again.
    fresh = consent_page()
    graph = await graph_on(FakeMcp(FakePage(url="about:blank", title="", heading=None, elements=[]),
                                   pages={URL: fresh}), upload_root, without_notice(profile), saver)
    ask = (await graph.ainvoke(Command(resume={"approve": True, "nonce": ask["nonce"]}), cfg("t")))
    ask = ask["__interrupt__"][0].value
    assert ask["kind"] == "approve_submit" and [a["done"] for a in ask["agree"]] == [False] and not fresh.find("e4").checked


async def test_s5_a_round_that_changes_nothing_still_counts(profile, upload_root):
    graph = await graph_on(FakeMcp(open_page()), upload_root, without_notice(profile), InMemorySaver())
    result = await graph.ainvoke({"task_id": "t", "url": URL}, cfg("t"))
    asked = 0
    while "__interrupt__" in result and asked < 10:
        asked += 1
        result = await graph.ainvoke(Command(resume={"answers": {"e3": "60"}}), cfg("t"))  # never says the other one
    assert result["status"] == "stuck" and asked <= 6


async def test_s5_new_answers_each_time_keep_the_run_going(profile, upload_root):
    graph = await graph_on(FakeMcp(open_page()), upload_root, without_notice(profile), InMemorySaver())
    result = await graph.ainvoke({"task_id": "t", "url": URL}, cfg("t"))
    for n in range(8):  # more rounds than MAX_FILL_ROUNDS, each with something new
        result = await graph.ainvoke(Command(resume={"answers": {"e3": str(30 + n)}}), cfg("t"))
        assert result["__interrupt__"][0].value["kind"] == "needs_input"


# --------------------------------------------------------------------------- small items


@pytest.mark.parametrize("typed, stored", [
    ("linkedin.com/in/demo-candidate", "https://linkedin.com/in/demo-candidate"),
    ("www.linkedin.com/in/demo", "https://www.linkedin.com/in/demo"),
    ("//github.com/demo", "https://github.com/demo"),
    ("http://example.com/me", "http://example.com/me"),
    ("https://example.com/me", "https://example.com/me"),
])
def test_a_link_without_a_scheme_gets_https(typed, stored):
    from app.autopilot.memory import typed_value

    fact = CandidateFact(key=FactKey.LINKEDIN_URL, value=typed, status=FactStatus.VERIFIED, source="user:t")
    assert fact.value == stored
    assert typed_value(FactKey.GITHUB_URL, typed) == stored


@pytest.mark.parametrize("typed", ["my linkedin", "ftp://example.com", "linkedin", "in/demo"])
def test_what_is_not_a_link_is_still_refused(typed):
    with pytest.raises(ValueError, match="not a web address"):
        CandidateFact(key=FactKey.LINKEDIN_URL, value=typed, status=FactStatus.VERIFIED, source="user:t")


def test_other_facts_are_not_given_a_scheme():
    fact = CandidateFact(key=FactKey.FULL_NAME, value="example.com", status=FactStatus.VERIFIED, source="user:t")
    assert fact.value == "example.com"


async def test_a_consent_before_the_next_step_is_given_in_the_panel_and_only_there(profile, upload_root):
    """The user pressed Continue four times without finding the box in the other window (24 Dec). On a step that ends with
    Next the site wants the consent now, so the panel asks for it: only the user's own press ticks it."""
    page = consent_page()
    page.elements[-1] = El("button", "Next", "e9")
    graph = await graph_on(FakeMcp(page, harness=True), upload_root, profile, InMemorySaver())
    ask = (await graph.ainvoke({"task_id": "t", "url": URL}, cfg("t")))["__interrupt__"][0].value
    q = next(q for q in ask["questions"] if q["label"].startswith("I agree"))
    assert q["outcome"] == "user_only" and q["kind"] == "declaration" and q["proposed"] is None
    ask = (await graph.ainvoke(Command(resume={"answers": {q["ref"]: "true"}}), cfg("t")))["__interrupt__"][0].value
    assert ask["kind"] == "needs_input" and not page.find("e4").checked, "an ordinary answer must not tick a consent"
    for _ in range(6):  # pressing Continue without agreeing never ends the run; the panel says it is still open
        ask = (await graph.ainvoke(Command(resume={"answers": {}, "by_user": True}), cfg("t")))["__interrupt__"][0].value
    assert ask["kind"] == "needs_input" and ask["again"]
    ask = (await graph.ainvoke(Command(resume={"declared": {q["ref"]: "true"}}), cfg("t")))["__interrupt__"][0].value
    assert page.find("e4").checked and [x["outcome"] for x in ask["questions"]] == ["confirm_next"]
