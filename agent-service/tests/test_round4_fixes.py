"""Round 4, s3 to s5 and the small items, on the fake browser (the gates themselves need real Chromium)."""

from __future__ import annotations

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.browser.gateway import BrowserGateway, GatewayConfig
from app.forms.planner import Outcome, build_plan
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
