"""Fake-browser regression tests for the reviewer's gate findings (docs/REVIEW_GATES.md).

These are NOT the reviewer's gates. The gates run in real Chromium
(tests/test_review_gates*.py); these pin the same behaviour against the
in-memory fake so the default suite catches a regression without a browser.
"""

from __future__ import annotations

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.browser.gateway import BrowserGateway, GatewayConfig
from app.workflow.application_graph import build_application_graph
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
