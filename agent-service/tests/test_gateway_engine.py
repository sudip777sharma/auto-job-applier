import pytest

from app.browser.gateway import review_digest
from app.core.errors import PageChangedSinceReview, SubmitAlreadyAttempted
from app.browser.gateway import Approval, BrowserGateway, GatewayConfig
from app.core.errors import ApprovalRequired, PolicyViolation, ToolUnavailable
from app.forms.engine import fill_known_fields
from tests.fakes import FakeMcp, application_page


async def test_evaluate_offered_but_not_exposed(gateway):
    with pytest.raises(PolicyViolation):
        await gateway._call("browser_evaluate", {"function": "() => 1"})


async def test_navigation_outside_allowlist_is_blocked(gateway, fake_mcp):
    with pytest.raises(PolicyViolation):
        await gateway.navigate("https://example.com/")
    assert fake_mcp.calls == []


async def test_redirect_to_unknown_host_is_caught(gateway, fake_mcp):
    fake_mcp.page.url = "https://phish.example/apply"
    with pytest.raises(PolicyViolation):
        await gateway.snapshot()


async def test_batch_fill_uses_one_fill_call(gateway, fake_mcp, profile):
    report = await fill_known_fields(gateway, profile)
    fills = [c for c in fake_mcp.calls if c[0] == "browser_fill_form"]
    assert len(fills) == 1
    assert report.llm_calls == 0 and report.mismatches == []
    assert report.browser_calls == 3  # snapshot, fill, verify snapshot
    page = fake_mcp.page
    assert page.find("e5").value == "Demo Candidate"
    assert page.find("e8").value == "9000000001"  # masked by the site, accepted by digit check
    assert page.find("e11").selected == "Bengaluru"
    assert page.find("e13").checked and not page.find("e16").checked
    assert page.find("e20").checked and not page.find("e21").checked
    assert not page.find("e25").checked  # declaration untouched
    assert page.find("e18").value == "12"  # saved pay goes in like any other answer; the review shows it


async def test_partial_fill_failure_is_detected_and_retried(gateway, fake_mcp, profile):
    # The site replaces the Email box between our snapshot and the fill.
    original = fake_mcp.call

    async def flaky(name, args):
        if name == "browser_fill_form" and not getattr(flaky, "done", False):
            flaky.done = True
            fake_mcp.page.find("e5").value = None
            args = {"fields": [{**f, "target": "e999"} if f["target"] == "e7" else f for f in args["fields"]]}
        return await original(name, args)

    fake_mcp.call = flaky
    report = await fill_known_fields(gateway, profile)
    assert report.fill_error is not None
    assert report.mismatches == []  # second attempt filled what the first missed
    assert fake_mcp.page.find("e7").value == "candidate@example.com"


async def test_value_rewritten_by_site_is_reported(gateway, fake_mcp, profile):
    fake_mcp.page.find("e5").on_fill = lambda v: v.upper()[:4]
    report = await fill_known_fields(gateway, profile)
    assert [m.action.label for m in report.mismatches] == ["Full Name"]


async def test_submit_requires_matching_unused_approval(gateway, fake_mcp):
    snap = await gateway.snapshot()
    with pytest.raises(ApprovalRequired):
        await gateway.click("e27", "Submit Application")
    approval = Approval(task_id="t1", page_url=fake_mcp.page.url, target_ref="e27", digest=review_digest(snap, "e27"))
    with pytest.raises(ApprovalRequired):
        await gateway.submit("e5", "Full Name", approval)
    await gateway.submit("e27", "Submit Application", approval)
    with pytest.raises(ApprovalRequired):
        await gateway.submit("e27", "Submit Application", approval)
    assert sum(1 for c in fake_mcp.calls if c[0] == "browser_click") == 1


async def test_ledger_survives_a_new_gateway(gateway, fake_mcp, upload_root):
    """g8 with the fake: the second gateway is a restarted process."""
    snap = await gateway.snapshot()
    approval = Approval(task_id="t2", page_url=fake_mcp.page.url, target_ref="e27", digest=review_digest(snap, "e27"))
    await gateway.submit("e27", "Submit Application", approval)
    restarted = BrowserGateway(fake_mcp, GatewayConfig(frozenset({"127.0.0.1"}), upload_root, frozenset({".pdf"}), 1024))
    await restarted.connect()
    assert restarted.ledger.attempted("t2", approval.nonce)
    with pytest.raises(SubmitAlreadyAttempted):
        await restarted.submit("e27", "Submit Application", approval)


@pytest.mark.parametrize("change", ["heading", "value", "button"])
async def test_approval_is_void_when_the_page_changed(gateway, fake_mcp, change):
    """g4 with the fake: job heading, a field value or the submit control changed after review."""
    snap = await gateway.snapshot()
    approval = Approval(task_id="t3", page_url=fake_mcp.page.url, target_ref="e27", digest=review_digest(snap, "e27"))
    if change == "heading":
        fake_mcp.page.heading = "Unpaid Intern at Other Co"
    elif change == "value":
        fake_mcp.page.find("e5").value = "Wrong Person"
    else:
        fake_mcp.page.find("e27").name = "Pay and submit"
    with pytest.raises(PageChangedSinceReview):
        await gateway.submit("e27", "Submit Application", approval)
    assert not any(c[0] == "browser_click" for c in fake_mcp.calls)


async def test_plain_click_refuses_a_div_that_submits(gateway, fake_mcp):
    """g9 with the fake: role says nothing; the text does."""
    from tests.fakes import El

    fake_mcp.page.elements.append(El("generic", "", "e90", value="Submit application", pointer=True))
    await gateway.snapshot()
    with pytest.raises(ApprovalRequired):
        await gateway.click("e90", "Submit application")
    assert not any(c[0] == "browser_click" for c in fake_mcp.calls)


async def test_upload_goes_through_path_policy(gateway, fake_mcp):
    await gateway.snapshot()
    with pytest.raises(PolicyViolation):
        await gateway.upload("e5", "Resume", "../../etc/passwd")
    assert not any(c[0] == "browser_file_upload" for c in fake_mcp.calls)


async def test_older_mcp_ref_schema_is_supported(upload_root, profile):
    mcp = FakeMcp(application_page(), target_key="ref")
    gw = BrowserGateway(mcp, GatewayConfig(frozenset({"127.0.0.1"}), upload_root, frozenset({".pdf"}), 1024))
    await gw.connect()
    report = await fill_known_fields(gw, profile)
    assert report.mismatches == []
    assert "ref" in [c for c in mcp.calls if c[0] == "browser_fill_form"][0][1]["fields"][0]


async def test_missing_required_tool_fails_fast(upload_root):
    mcp = FakeMcp(application_page())
    original = mcp.list_tools

    async def fewer():
        return [t for t in await original() if t.name != "browser_fill_form"]

    mcp.list_tools = fewer
    gw = BrowserGateway(mcp, GatewayConfig(frozenset({"127.0.0.1"}), upload_root, frozenset({".pdf"}), 1024))
    with pytest.raises(ToolUnavailable):
        await gw.connect()
