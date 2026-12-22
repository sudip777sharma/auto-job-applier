"""Round 5, part 1: the barrier's keys, a stand-in browser as strict as Playwright, and a next page that didn't load."""

from __future__ import annotations

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.browser import policy
from app.browser.gateway import BrowserGateway, GatewayConfig
from app.core.errors import PolicyViolation
from tests.fakes import El, FakeMcp, FakePage, playwright_knows
from tests.test_review_fixes import URL, button_report, cfg, first_time_next, run, two_steps


# --------------------------------------------------------------------------- 1, 2: keys Playwright knows


@pytest.mark.parametrize("key", ["ScrollLock", "Pause", "F1", "F12", "Enter", "a", "A", "Shift+A", "Control+a",
                                 "ControlOrMeta+c", "+", "Tab"])
def test_the_stand_in_accepts_what_playwright_accepts(key):
    assert playwright_knows(key)


@pytest.mark.parametrize("key", ["F13", "F23", "F24", "", "Scroll Lock", "pause", "Ctrl+a", "Shift+"])
def test_the_stand_in_refuses_what_playwright_refuses(key):
    assert not playwright_knows(key)


def test_the_barrier_keys_are_keys_playwright_knows():
    assert policy.BARRIER_KEYS == {policy.ARM_KEY, policy.RELEASE_KEY}
    assert all(playwright_knows(k) for k in policy.BARRIER_KEYS)


async def test_an_unknown_key_fails_like_the_real_browser(tmp_path):
    mcp = FakeMcp(FakePage(url=URL, title="t", heading="h", elements=[]), harness=True)
    text = await mcp.call("browser_press_key", {"key": "F23"})
    assert text.startswith("### Error") and 'Unknown key: "F23"' in text
    gw = BrowserGateway(mcp, GatewayConfig(frozenset({"127.0.0.1"}), tmp_path, frozenset({".pdf"}), 10**6))
    await gw.connect()
    with pytest.raises(PolicyViolation):  # the gateway never presses anything but the barrier's keys
        await gw._call("browser_press_key", {"key": "Enter"})
    assert (await gw._call("browser_press_key", {"key": "ScrollLock"})).startswith("### Result")


async def test_a_two_step_form_is_filled_through_the_barrier(profile, upload_root):
    """The reviewer's failure: every fill ended with 'Unknown key'. Now the whole run reaches the review."""
    page = two_steps([El("textbox", "Full Name", "e2", required=True)],
                     [El("textbox", "Email", "e2", required=True)])
    mcp, saver = FakeMcp(page, harness=True), InMemorySaver()
    _, ask = await run(mcp, upload_root, profile, saver, {"task_id": "t", "url": URL})
    q = first_time_next(ask)
    assert q is not None
    _, ask = await run(mcp, upload_root, profile, saver, Command(resume={"answers": {q["ref"]: "next"}}))
    assert ask["kind"] == "approve_submit"
    pressed = [c[1]["key"] for c in mcp.calls if c[0] == "browser_press_key"]
    assert "ScrollLock" in pressed and all(playwright_knows(k) for k in pressed)


# --------------------------------------------------------------------------- 4: the next page didn't load


def breaks_on_next(recovers_to: str | None = None) -> FakePage:
    page = FakePage(url=URL, title="t", heading="Step 1", elements=[])

    def fail(p):
        p.url, p.title, p.heading, p.elements, p.controls = "chrome-error://chromewebdata/", "", None, [], None
        p.texts.append("This site can't be reached")

    page.elements = [El("textbox", "Full Name", "e2", required=True), El("button", "Next", "e9", on_click=fail)]
    page.controls = [button_report("Next", "button")]
    return page


async def to_the_error_page(mcp, upload_root, profile, saver):
    _, ask = await run(mcp, upload_root, profile, saver, {"task_id": "t", "url": URL})
    q = first_time_next(ask)
    return await run(mcp, upload_root, profile, saver, Command(resume={"answers": {q["ref"]: "next"}}))


async def test_a_next_page_that_does_not_load_is_said_in_plain_words(profile, upload_root):
    mcp, saver = FakeMcp(breaks_on_next(), harness=True), InMemorySaver()
    result, ask = await to_the_error_page(mcp, upload_root, profile, saver)
    assert ask is not None and ask["kind"] == "needs_input" and ask["can_take_control"]
    q = ask["questions"][0]
    assert q["outcome"] == "user_only" and q["label"] == "The site's next page didn't load"
    assert "Only http" not in q["reason"] and "Take control" in q["reason"] and "Agent browser" in q["reason"]


async def test_after_the_user_fixes_it_the_agent_carries_on_from_the_page_they_left(profile, upload_root):
    mcp, saver = FakeMcp(breaks_on_next(), harness=True), InMemorySaver()
    await to_the_error_page(mcp, upload_root, profile, saver)
    navigations = sum(1 for c in mcp.calls if c[0] == "browser_navigate")
    # The user reloads in the agent's browser and lands on step 2.
    p = mcp.page
    p.url, p.heading, p.texts = "http://127.0.0.1:8765/apply/2", "Step 2", []
    p.elements = [El("textbox", "Email", "e2", required=True), El("button", "Submit application", "e9")]
    p.controls = []
    _, ask = await run(mcp, upload_root, profile, saver, Command(resume={"answers": {"continue": "yes"}}))
    assert ask["kind"] == "approve_submit"
    assert sum(1 for c in mcp.calls if c[0] == "browser_navigate") == navigations, "it went back to the start"


async def test_still_not_loaded_after_resume_asks_again(profile, upload_root):
    mcp, saver = FakeMcp(breaks_on_next(), harness=True), InMemorySaver()
    await to_the_error_page(mcp, upload_root, profile, saver)
    _, ask = await run(mcp, upload_root, profile, saver, Command(resume={"answers": {"continue": "yes"}}))
    assert ask["kind"] == "needs_input" and ask["questions"][0]["label"] == "The site's page didn't load"


async def test_other_schemes_are_still_refused(tmp_path):
    page = FakePage(url="file:///etc/passwd", title="t", heading="h", elements=[])
    gw = BrowserGateway(FakeMcp(page), GatewayConfig(frozenset({"127.0.0.1"}), tmp_path, frozenset({".pdf"}), 10**6))
    await gw.connect()
    with pytest.raises(PolicyViolation, match="Only http and https"):
        await gw.snapshot()
