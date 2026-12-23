from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.profile.models import FactKey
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


DECLARES = "I declare that the information provided is true and correct"


def without(profile, *keys):
    from app.profile.models import CandidateProfile

    return CandidateProfile.from_facts([f for f in profile.facts.values() if f.key not in keys])


async def test_pauses_with_questions_and_never_submits_unasked(gateway, fake_mcp, profile):
    graph, result = await start(gateway, without(profile, FactKey.EXPECTED_CTC))
    ask = interrupt_of(result)
    assert ask["kind"] == "needs_input"
    assert [q["label"] for q in ask["questions"]] == ["Expected CTC (LPA)"]  # the declaration waits for the review
    assert "Test submission successful" not in fake_mcp.page.texts
    assert not any(c[0] == "browser_click" for c in fake_mcp.calls)


async def test_what_is_saved_goes_straight_to_the_review_and_the_declaration_with_the_press_that_sends(gateway, fake_mcp, profile):
    graph, result = await start(gateway, profile)
    review = interrupt_of(result)
    assert review["kind"] == "approve_submit" and review["submit_label"] == "Submit Application"
    assert {f["label"] for f in review["filled"]} >= {"Full Name", "Email", "Expected CTC (LPA)"}
    assert next(f for f in review["filled"] if f["label"] == "Expected CTC (LPA)")["check"]  # pay stands out
    assert review["agree"] == [{"label": DECLARES, "value": "true", "done": False}]
    assert not fake_mcp.page.find("e25").checked, "nothing is agreed to before the user pressed send"
    result = await graph.ainvoke(Command(resume={"approve": True, "nonce": review["nonce"]}), cfg())
    assert result["status"] == "submitted" and fake_mcp.page.find("e25").checked
    assert "Test submission successful" in fake_mcp.page.texts
    kinds = [e["kind"] for e in result["events"]]
    assert kinds[0] == "opened" and kinds[-1] == "submitted" and "agreed" in kinds


async def test_dont_send_agrees_to_nothing(gateway, fake_mcp, profile):
    graph, _ = await start(gateway, profile)
    result = await graph.ainvoke(Command(resume={"approve": False}), cfg())
    assert result["status"] == "cancelled" and not fake_mcp.page.find("e25").checked


async def test_a_declaration_the_user_ticked_is_shown_as_agreed(gateway, fake_mcp, profile):
    graph, result = await start(gateway, without(profile, FactKey.EXPECTED_CTC))
    fake_mcp.page.find("e25").checked = True
    review = interrupt_of(await graph.ainvoke(Command(resume={"answers": {"e18": "12"}}), cfg()))
    assert review["agree"] == [{"label": DECLARES, "value": "true", "done": True}]
    result = await graph.ainvoke(Command(resume={"approve": True, "nonce": review["nonce"]}), cfg())
    assert result["status"] == "submitted" and "agreed" not in [e["kind"] for e in result["events"]]


async def test_a_page_that_changes_when_agreeing_is_reviewed_again(gateway, fake_mcp, profile):
    graph, result = await start(gateway, profile)
    review = interrupt_of(result)
    box, other = fake_mcp.page.find("e25"), fake_mcp.page.find("e5")
    original = fake_mcp.call

    async def ticking_changes_a_name(name, args):
        out = await original(name, args)
        if box.checked:
            other.value = "Somebody Else"
        return out

    fake_mcp.call = ticking_changes_a_name
    result = await graph.ainvoke(Command(resume={"approve": True, "nonce": review["nonce"]}), cfg())
    assert interrupt_of(result).get("nonce") != review["nonce"] and "Test submission successful" not in fake_mcp.page.texts


async def test_an_ordinary_answer_never_ticks_a_declaration(gateway, fake_mcp, profile):
    graph, _ = await start(gateway, without(profile, FactKey.EXPECTED_CTC))
    result = await graph.ainvoke(Command(resume={"answers": {"e18": "12", "e25": "true"}}), cfg())
    assert not fake_mcp.page.find("e25").checked and interrupt_of(result)["agree"][0]["done"] is False


async def test_stale_or_missing_approval_does_not_submit(gateway, fake_mcp, profile):
    graph, _ = await start(gateway, profile)
    result = await graph.ainvoke(Command(resume={"approve": True, "nonce": "replayed-or-guessed"}), cfg())
    assert result["status"] == "cancelled"
    assert "Test submission successful" not in fake_mcp.page.texts


async def test_resume_from_checkpoint_does_not_redo_browser_work(gateway, fake_mcp, profile):
    saver = InMemorySaver()
    graph, _ = await start(gateway, without(profile, FactKey.EXPECTED_CTC), saver)
    navigations = sum(1 for c in fake_mcp.calls if c[0] == "browser_navigate")
    # A new graph object (as after a process restart) resumes from the saved checkpoint.
    graph2 = build_application_graph(gateway, profile, saver)
    fake_mcp.page.find("e25").checked = True
    result = await graph2.ainvoke(Command(resume={"answers": {"e18": "12"}}), cfg())
    assert interrupt_of(result)["kind"] == "approve_submit"
    assert sum(1 for c in fake_mcp.calls if c[0] == "browser_navigate") == navigations


async def test_unanswerable_form_stops_after_bounded_rounds(gateway, profile):
    graph, result = await start(gateway, without(profile, FactKey.EXPECTED_CTC))
    for _ in range(5):
        if "__interrupt__" not in result:
            break
        result = await graph.ainvoke(Command(resume={"answers": {}}), cfg())
    assert result["status"] == "stuck"
