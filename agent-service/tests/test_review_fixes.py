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
