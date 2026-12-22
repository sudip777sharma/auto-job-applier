"""Round 5, part 3: take control at any time, learn from what the user did, offer it again, and carry on.
Stand-in browser, scripted model, PostgreSQL. Not a real browser."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.browser.gateway import BrowserGateway, GatewayConfig
from app.core.errors import PausedByUser
from app.llm.client import ScriptedLlm
from app.llm.tasks import ProcedureDraft, ProcedureStep
from app.skills import registry as skills
from app.workflow.application_graph import Services, build_application_graph
from tests.fakes import El, FakeMcp, FakePage
from tests.test_review_fixes import URL, cfg

HEARD = "Highest qualification"  # a profile fact the synthetic profile lacks: the agent has to ask


def form() -> FakePage:
    """A form whose one unknown is a dropdown the profile can't answer: the obstacle."""
    def sent(p):
        p.texts.append("Thank you for applying")

    return FakePage(url=URL, title="t", heading="Apply", elements=[
        El("textbox", "Full Name", "e2", required=True),
        El("combobox", HEARD, "e3", required=True, options=["Choose", "B.Tech", "M.Tech"]),
        El("button", "Submit application", "e9", on_click=sent)])


def procedure(*steps: dict, name="highest_qualification") -> str:
    return json.dumps({"name": name, "purpose": "Answer the qualification dropdown", "steps": list(steps),
                       "expected_outcome": "the dropdown is answered"})


SELECT_LINKEDIN = {"action": "select", "role": "combobox", "label": HEARD, "value_source": "literal_option",
                   "value_key": "B.Tech"}


async def graph(mcp, profile, saver, pg=None, llm=None):
    gw = BrowserGateway(mcp, GatewayConfig(frozenset({"127.0.0.1"}), None, frozenset({".pdf"}), 10**6))
    await gw.connect()
    return build_application_graph(gw, profile, saver, Services(conn=pg, llm=llm)), gw


def interrupt(result):
    return result["__interrupt__"][0].value if "__interrupt__" in result else None


async def user_does(page: FakePage, *actions: dict) -> dict:
    """The user acts in the agent's browser; the harness records what they click and choose."""
    t0 = int(time.time() * 1000)
    for i, a in enumerate(actions):
        page.recorded.append({**a, "t": t0 + i + 1})
        if a["type"] == "select":
            page.find("e3").selected = a["value"]
    return {"started_ms": t0, "ended_ms": t0 + 10_000, "goal": "get past this on the form", "labels": [HEARD]}


# --------------------------------------------------------------------------- 1. pause at any time


async def test_a_pause_takes_effect_before_the_next_browser_action(profile, tmp_path):
    mcp = FakeMcp(FakePage(url="http://127.0.0.1/", title="", elements=[]), pages={URL: form()}, harness=True)
    g, gw = await graph(mcp, profile, InMemorySaver())

    original = mcp.call
    once = []

    async def call(name, arguments):
        out = await original(name, arguments)
        if name == "browser_fill_form" and not once:
            once.append(1)
            gw.request_pause()  # the user presses Take control while the agent is typing
        return out

    mcp.call = call
    result = await g.ainvoke({"task_id": "t", "url": URL}, cfg("t"))
    ask = interrupt(result)
    assert ask["kind"] == "needs_input" and ask["paused"] is True and ask["questions"] == []
    names = [c[0] for c in mcp.calls]
    after_fill = names[names.index("browser_fill_form") + 1:]
    assert after_fill in ([], ["browser_press_key"]), f"the agent kept working: {after_fill}"
    assert all(c == ("browser_press_key", {"key": "Pause"}) for c in mcp.calls[len(names) - len(after_fill):]), \
        "only the barrier's release (so the user can act) may follow"
    # The user answers the dropdown in the browser and hands back; the agent reads the page and carries on.
    mcp.page.find("e3").selected = "M.Tech"
    navigations = sum(1 for c in mcp.calls if c[0] == "browser_navigate")
    gw.hand_back()
    result = await g.ainvoke(Command(resume={"answers": {}, "after_control": True}), cfg("t"))
    review = interrupt(result)
    assert review["kind"] == "approve_submit", (review, result.get("events", [])[-4:])
    assert sum(1 for c in mcp.calls if c[0] == "browser_navigate") == navigations, "it started again from the start"
    assert "Thank you for applying" not in mcp.page.texts


async def test_a_pause_asked_for_before_the_run_does_nothing_in_the_browser(profile):
    mcp = FakeMcp(FakePage(url="http://127.0.0.1/", title="", elements=[]), pages={URL: form()}, harness=True)
    g, gw = await graph(mcp, profile, InMemorySaver())
    gw.request_pause()
    ask = interrupt(await g.ainvoke({"task_id": "t", "url": URL}, cfg("t")))
    assert ask["paused"] and [c[0] for c in mcp.calls] in ([], ["browser_press_key"])


async def test_outside_the_workflow_a_pause_waits_for_the_hand_back(profile):
    """Reading a job page isn't a workflow step: the next call waits instead of ending anything."""
    mcp = FakeMcp(form(), harness=True)
    gw = BrowserGateway(mcp, GatewayConfig(frozenset({"127.0.0.1"}), None, frozenset({".pdf"}), 10**6))
    await gw.connect()
    gw.request_pause()
    task = asyncio.create_task(gw.snapshot())
    await asyncio.sleep(0.05)
    assert not task.done() and mcp.calls == []
    gw.hand_back()
    await asyncio.wait_for(task, 1)
    assert mcp.calls[0][0] == "browser_snapshot"


async def test_once_next_is_pressed_the_agent_reads_what_it_did_before_pausing(profile):
    from tests.test_review_fixes import button_report, two_steps

    page = two_steps([El("textbox", "Full Name", "e2", required=True)], [El("textbox", "Email", "e2", required=True)])
    mcp = FakeMcp(page, harness=True)
    g, gw = await graph(mcp, profile, InMemorySaver())
    ask = interrupt(await g.ainvoke({"task_id": "t", "url": URL}, cfg("t")))
    original = mcp.call

    async def call(name, arguments):
        out = await original(name, arguments)
        if name == "browser_click":
            gw.request_pause()  # Take control right as Next is pressed
        return out

    mcp.call = call
    ask = interrupt(await g.ainvoke(Command(resume={"answers": {ask["questions"][0]["ref"]: "next"}}), cfg("t")))
    assert ask["paused"]
    names = [c[0] for c in mcp.calls]
    after = names[names.index("browser_click") + 1:]
    assert "browser_snapshot" in after and "browser_console_messages" in after, "what Next did was not read"
    assert "browser_fill_form" not in after, "the next step was filled while the user had control"


# --------------------------------------------------------------------------- 2, 3. record, and ask Keep or Forget


async def to_the_obstacle(pg, profile, llm, mcp=None, task="t1"):
    mcp = mcp or FakeMcp(FakePage(url="http://127.0.0.1/", title="", elements=[]), pages={URL: form()}, harness=True)
    g, gw = await graph(mcp, profile, InMemorySaver(), pg, llm)
    ask = interrupt(await g.ainvoke({"task_id": task, "url": URL}, cfg(task)))
    return g, gw, mcp, ask


async def test_what_the_user_did_is_shown_in_plain_words_to_keep_or_forget(pg, profile):
    llm = ScriptedLlm({"extract_procedure": [procedure(SELECT_LINKEDIN)]})
    g, gw, mcp, ask = await to_the_obstacle(pg, profile, llm)
    assert [q["label"] for q in ask["questions"]] == [HEARD]
    handoff = await user_does(mcp.page, {"type": "select", "role": "combobox", "label": HEARD, "value": "B.Tech"})
    ask = interrupt(await g.ainvoke(Command(resume={"answers": {}, "after_control": True, "handoff": handoff}), cfg("t1")))
    skill = ask["learned_skill"]
    assert ask["kind"] == "needs_input" and skill["decided"] is False
    assert skill["plain"] == [f"Choose \u201cB.Tech\u201d in \u201c{HEARD}\u201d"]
    assert skill["obstacle"]["labels"] == [HEARD] and skill["obstacle"]["step"]
    prompt = llm.prompts[-1][1]
    assert "B.Tech" in prompt  # a chosen option is kept; typed text never is (redacted by the harness)
    review = interrupt(await g.ainvoke(Command(resume={"answers": {}, "confirm_skill": True}), cfg("t1")))
    assert review["kind"] == "approve_submit"
    row = pg.execute("SELECT status, obstacle FROM skills WHERE name = 'highest_qualification'").fetchone()
    assert row["status"] == "validated" and row["obstacle"]["labels"] == [HEARD]


async def test_forget_means_never_again(pg, profile):
    llm = ScriptedLlm({"extract_procedure": [procedure(SELECT_LINKEDIN)]})
    g, gw, mcp, ask = await to_the_obstacle(pg, profile, llm)
    handoff = await user_does(mcp.page, {"type": "select", "role": "combobox", "label": HEARD, "value": "B.Tech"})
    await g.ainvoke(Command(resume={"answers": {}, "after_control": True, "handoff": handoff}), cfg("t1"))
    await g.ainvoke(Command(resume={"answers": {}, "confirm_skill": False}), cfg("t1"))
    assert pg.execute("SELECT status FROM skills").fetchone()["status"] == "retired"
    assert skills.find_for(pg, "127.0.0.1", "", [HEARD]) == []


@pytest.mark.parametrize("did, extracted", [
    ([], None),                                                                       # nothing done: no model call
    ([{"type": "focus", "role": "textbox", "label": "Full Name"}], None),             # only looked around
    ([{"type": "click", "role": "button", "label": "Sign in"}],
     procedure({"action": "click", "role": "button", "label": "Sign in"})),           # a sign-in step
    ([{"type": "click", "role": "button", "label": "Submit application"}],
     procedure({"action": "click", "role": "button", "label": "Submit application"})),  # a submit
    ([{"type": "check", "role": "checkbox", "label": "I agree to the terms and conditions"}],
     procedure({"action": "check", "role": "checkbox", "label": "I agree to the terms and conditions"})),
])
async def test_nothing_useful_or_allowed_means_no_question(pg, profile, did, extracted):
    llm = ScriptedLlm({"extract_procedure": [extracted] if extracted else []})
    g, gw, mcp, ask = await to_the_obstacle(pg, profile, llm)
    handoff = await user_does(mcp.page, *did)
    mcp.page.find("e3").selected = "B.Tech"  # the user did answer it, one way or another
    nxt = interrupt(await g.ainvoke(Command(resume={"answers": {}, "after_control": True, "handoff": handoff}), cfg("t1")))
    assert nxt["kind"] == "approve_submit" and not nxt.get("learned_skill")
    assert pg.execute("SELECT count(*) AS n FROM skills WHERE status <> 'retired'").fetchone()["n"] == 0
    if extracted is None:
        assert not llm.calls


# --------------------------------------------------------------------------- 4. reuse


async def keep_a_skill(pg, profile):
    llm = ScriptedLlm({"extract_procedure": [procedure(SELECT_LINKEDIN)]})
    g, gw, mcp, ask = await to_the_obstacle(pg, profile, llm)
    handoff = await user_does(mcp.page, {"type": "select", "role": "combobox", "label": HEARD, "value": "B.Tech"})
    await g.ainvoke(Command(resume={"answers": {}, "after_control": True, "handoff": handoff}), cfg("t1"))
    await g.ainvoke(Command(resume={"answers": {}, "confirm_skill": True}), cfg("t1"))


async def test_the_same_obstacle_on_the_same_site_offers_the_skill(pg, profile):
    await keep_a_skill(pg, profile)
    g, gw, mcp, ask = await to_the_obstacle(pg, profile, None, task="t2")
    offer = ask["questions"][0]
    assert offer["outcome"] == "use_skill" and offer["label"] == "I learned this last time. Do it?"
    assert "B.Tech" in offer["reason"] and offer["options"] == ["yes", "no"]
    assert mcp.page.find("e3").selected in (None, "Choose"), "it ran before being asked"
    result = await g.ainvoke(Command(resume={"answers": {offer["ref"] or offer["key"]: "yes"}}), cfg("t2"))
    review = interrupt(result)
    assert review["kind"] == "approve_submit" and mcp.page.find("e3").selected == "B.Tech", (review, result.get("events", [])[-5:])
    assert any("I did what I learned on 127.0.0.1" in n for n in review["notes"])
    assert ("browser_press_key", {"key": "ScrollLock"}) in mcp.calls, "the skill ran without the send barrier"
    assert pg.execute("SELECT count(*) AS n FROM skill_runs WHERE ok").fetchone()["n"] == 1


async def test_saying_no_does_it_by_hand(pg, profile):
    await keep_a_skill(pg, profile)
    g, gw, mcp, ask = await to_the_obstacle(pg, profile, None, task="t2")
    offer = ask["questions"][0]
    ask = interrupt(await g.ainvoke(Command(resume={"answers": {offer["key"]: "no"}}), cfg("t2")))
    assert ask["kind"] == "needs_input" and [q["label"] for q in ask["questions"]] == [HEARD]
    assert mcp.page.find("e3").selected in (None, "Choose")


async def test_after_two_good_runs_it_runs_without_asking_and_says_so(pg, profile):
    await keep_a_skill(pg, profile)
    for task in ("t2", "t3"):
        g, gw, mcp, ask = await to_the_obstacle(pg, profile, None, task=task)
        await g.ainvoke(Command(resume={"answers": {ask["questions"][0]["key"]: "yes"}}), cfg(task))
    assert pg.execute("SELECT status FROM skills").fetchone()["status"] == "trusted"
    g, gw, mcp, review = await to_the_obstacle(pg, profile, None, task="t4")
    assert review["kind"] == "approve_submit", "it asked again after two good runs"
    assert mcp.page.find("e3").selected == "B.Tech"
    assert any("without asking, as it worked twice before" in n for n in review["notes"])


async def test_a_skill_whose_targets_are_not_on_the_page_is_not_offered(pg, profile):
    await keep_a_skill(pg, profile)
    page = form()  # the same step of the same site, but the dropdown is gone and something else is asked
    page.elements[1] = El("textbox", "Current company", "e4", required=True)
    mcp = FakeMcp(FakePage(url="http://127.0.0.1/", title="", elements=[]), pages={URL: page}, harness=True)
    g, gw, mcp, ask = await to_the_obstacle(pg, profile, None, mcp=mcp, task="t2")
    assert [q["label"] for q in ask["questions"]] == ["Current company"]
    assert pg.execute("SELECT count(*) AS n FROM skill_runs").fetchone()["n"] == 0


async def test_a_skill_on_another_site_is_not_offered(pg, profile):
    await keep_a_skill(pg, profile)
    pg.execute("UPDATE skills SET domain = 'other.example'")
    pg.commit()
    g, gw, mcp, ask = await to_the_obstacle(pg, profile, None, task="t2")
    assert [q["outcome"] for q in ask["questions"]] == ["needs_user"]


async def test_a_page_that_sends_when_the_skill_runs_is_stopped_and_the_skill_forgotten(pg, profile):
    await keep_a_skill(pg, profile)
    class SendsOnChoose(FakeMcp):
        async def call(self, name, arguments):
            out = await super().call(name, arguments)
            if name == "browser_fill_form" and any(f.get("value") == "B.Tech" for f in arguments["fields"]):
                self.page.send("fetch POST /apply")  # the page's script sends when the option is chosen
            return out

    mcp = SendsOnChoose(FakePage(url="http://127.0.0.1/", title="", elements=[]), pages={URL: form()}, harness=True)
    g, gw, mcp, ask = await to_the_obstacle(pg, profile, None, mcp=mcp, task="t2")
    ask = interrupt(await g.ainvoke(Command(resume={"answers": {ask["questions"][0]["key"]: "yes"}}), cfg("t2")))
    assert any("try to send something" in n and "forgot that skill" in n for n in ask["notes"]), ask["notes"]
    assert pg.execute("SELECT status FROM skills").fetchone()["status"] == "retired"


# --------------------------------------------------------------------------- what a skill may never do


@pytest.mark.parametrize("step, unsafe", [
    (dict(action="click", role="button", label="Submit application"), True),
    (dict(action="click", role="button", label="Apply now"), True),
    (dict(action="click", role="button", label="Sign in with Google"), True),
    (dict(action="click", role="link", label="Log in"), True),
    (dict(action="fill", role="textbox", label="Password"), True),
    (dict(action="fill", role="textbox", label="Verification code"), True),
    (dict(action="check", role="checkbox", label="I declare that the information is true"), True),
    (dict(action="check", role="checkbox", label="I agree to the privacy policy"), True),
    (dict(action="upload", role="button", label="Resume"), True),
    (dict(action="navigate_within_site", role="link", label="Careers"), True),
    (dict(action="click", role="button", label="Not now"), False),
    (dict(action="click", role="button", label="Accept all cookies"), True),  # "accept" is submit-like to the gateway
    (dict(action="select", role="combobox", label=HEARD, value_source="literal_option", value_key="B.Tech"), False),
    (dict(action="check", role="checkbox", label="Willing to relocate"), False),
])
def test_what_a_skill_may_never_do(step, unsafe):
    assert (skills.unsafe_step(ProcedureStep(**step)) is not None) is unsafe


async def test_a_stored_unsafe_step_is_refused_when_run(profile):
    mcp = FakeMcp(form(), harness=True)
    gw = BrowserGateway(mcp, GatewayConfig(frozenset({"127.0.0.1"}), None, frozenset({".pdf"}), 10**6))
    await gw.connect()
    draft = ProcedureDraft.model_construct(name="x", purpose="x", preconditions=[], expected_outcome="x",
                                           steps=[ProcedureStep(action="click", role="button", label="Submit application")])
    results = await skills.run_procedure(gw, draft, profile)
    assert not results[0].ok and "refused" in results[0].detail
    assert not any(c[0] == "browser_click" for c in mcp.calls)
    assert "Thank you for applying" not in mcp.page.texts


def test_paused_by_user_is_an_agent_error():
    assert PausedByUser("x").code == "paused_by_user"


# --------------------------------------------------------------------------- the app: take control while it works

from tests.test_autopilot import NOTICE, env, practice_page, setup_profile, wait_phase  # noqa: E402,F401


def test_take_control_while_the_agent_works_then_resume(env):
    make = env[0]
    page = practice_page()
    with make(page) as c:
        setup_profile(c, env)
        c.put("/api/profile/facts/notice_period_days", json={"value": 30})
        original = c.mcp.call
        slow = {"on": True}

        async def call(name, arguments):
            if name == "browser_fill_form" and slow["on"]:
                await asyncio.sleep(0.5)  # the agent is typing when the user presses Take control
            return await original(name, arguments)

        c.mcp.call = call
        c.post("/api/auto/start", json={"url": ""})
        end = time.time() + 15
        while not any(c0 == "browser_fill_form" for c0, _ in c.mcp.calls) and time.time() < end:
            time.sleep(0.02)
        assert c.post("/api/auto/control", json={"action": "take"}).status_code == 200
        s = c.get("/api/auto/state").json()
        assert s["control"] is True
        slow["on"] = False
        s = wait_phase(c, "ask")
        assert s["control"] is True and s["interrupt"]["paused"] is True
        calls = len(c.mcp.calls)
        time.sleep(0.3)
        assert len(c.mcp.calls) == calls, "the agent used the browser while the user had control"
        # Answering is refused while the user has control; Resume hands back.
        assert c.post("/api/auto/reply", json={"answers": {}}).status_code == 409
        page.find("e5").value = "D. Candidate"  # the user changed their name on the form
        assert c.post("/api/auto/control", json={"action": "resume"}).status_code == 200
        s = wait_phase(c, "review")
        name = next(f for f in s["interrupt"]["filled"] if f["label"] == "Full Name")
        assert name["value"] == "D. Candidate" and page.find("e5").value == "D. Candidate"
        assert "Thank you for applying" not in page.texts
