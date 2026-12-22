from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.workflow.application_graph import build_application_graph

URL = "http://127.0.0.1:8765/job-application.html"


def cfg(task="t1"):
    return {"configurable": {"thread_id": task}, "recursion_limit": 30}


def interrupt_of(result):
    return result["__interrupt__"][0].value


async def start(gateway, profile, saver=None, task="t1"):
    graph = build_application_graph(gateway, profile, saver or InMemorySaver())
    result = await graph.ainvoke({"task_id": task, "url": URL}, cfg(task))
    return graph, result


async def test_pauses_with_questions_and_never_submits_unasked(gateway, fake_mcp, profile):
    graph, result = await start(gateway, profile)
    ask = interrupt_of(result)
    assert ask["kind"] == "needs_input"
    by_label = {q["label"]: q for q in ask["questions"]}
    assert by_label["Expected CTC (LPA)"]["outcome"] == "needs_approval"
    assert by_label["Expected CTC (LPA)"]["proposed"] == "12"
    assert by_label["I declare that the information provided is true and correct"]["outcome"] == "user_only"
    assert "Test submission successful" not in fake_mcp.page.texts
    assert not any(c[0] == "browser_click" for c in fake_mcp.calls)


async def test_full_flow_with_handoff_and_approval(gateway, fake_mcp, profile):
    graph, result = await start(gateway, profile)
    # The user approves the CTC value through the agent...
    result = await graph.ainvoke(Command(resume={"answers": {"e18": "12"}}), cfg())
    ask = interrupt_of(result)
    assert [q["label"] for q in ask["questions"]] == ["I declare that the information provided is true and correct"]
    # ...and ticks the declaration themselves in the browser.
    fake_mcp.page.find("e25").checked = True
    result = await graph.ainvoke(Command(resume={"answers": {}}), cfg())
    review = interrupt_of(result)
    assert review["kind"] == "approve_submit" and review["submit_label"] == "Submit Application"
    assert {f["label"] for f in review["filled"]} >= {"Full Name", "Email", "Expected CTC (LPA)"}
    result = await graph.ainvoke(Command(resume={"approve": True, "nonce": review["nonce"]}), cfg())
    assert result["status"] == "submitted"
    assert "Test submission successful" in fake_mcp.page.texts
    kinds = [e["kind"] for e in result["events"]]
    assert kinds[0] == "opened" and kinds[-1] == "submitted"


async def test_declaration_answer_is_not_relayed(gateway, fake_mcp, profile):
    graph, _ = await start(gateway, profile)
    result = await graph.ainvoke(Command(resume={"answers": {"e18": "12", "e25": "true"}}), cfg())
    assert not fake_mcp.page.find("e25").checked
    assert interrupt_of(result)["questions"][0]["outcome"] == "user_only"


async def test_stale_or_missing_approval_does_not_submit(gateway, fake_mcp, profile):
    graph, _ = await start(gateway, profile)
    fake_mcp.page.find("e25").checked = True
    result = await graph.ainvoke(Command(resume={"answers": {"e18": "12"}}), cfg())
    assert interrupt_of(result)["kind"] == "approve_submit"
    result = await graph.ainvoke(Command(resume={"approve": True, "nonce": "replayed-or-guessed"}), cfg())
    assert result["status"] == "cancelled"
    assert "Test submission successful" not in fake_mcp.page.texts


async def test_resume_from_checkpoint_does_not_redo_browser_work(gateway, fake_mcp, profile):
    saver = InMemorySaver()
    graph, _ = await start(gateway, profile, saver)
    navigations = sum(1 for c in fake_mcp.calls if c[0] == "browser_navigate")
    # A new graph object (as after a process restart) resumes from the saved checkpoint.
    graph2 = build_application_graph(gateway, profile, saver)
    fake_mcp.page.find("e25").checked = True
    result = await graph2.ainvoke(Command(resume={"answers": {"e18": "12"}}), cfg())
    assert interrupt_of(result)["kind"] == "approve_submit"
    assert sum(1 for c in fake_mcp.calls if c[0] == "browser_navigate") == navigations


async def test_unanswerable_form_stops_after_bounded_rounds(gateway, profile):
    graph, result = await start(gateway, profile)
    for _ in range(5):
        if "__interrupt__" not in result:
            break
        result = await graph.ainvoke(Command(resume={"answers": {}}), cfg())
    assert result["status"] == "stuck"
