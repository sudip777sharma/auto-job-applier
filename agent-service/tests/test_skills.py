import pytest

from app.llm.tasks import ProcedureDraft, ProcedureStep
from app.skills.registry import (SkillError, confirm_and_validate, get_skill, list_skills, record_run,
                                 run_procedure, save_draft)


def draft(steps):
    return ProcedureDraft(name="test page relocation", purpose="answer relocation", steps=steps,
                          expected_outcome="answered")


GOOD = [ProcedureStep(action="wait_for_text", role="", label="Job Application Form"),
        ProcedureStep(action="select", role="combobox", label="Preferred Location", value_source="literal_option",
                      value_key="Pune"),
        ProcedureStep(action="check", role="checkbox", label="Java")]


async def test_dry_run_resolves_without_acting(gateway, fake_mcp, profile):
    results = await run_procedure(gateway, draft(GOOD), profile, dry_run=True)
    assert all(r.ok for r in results)
    assert not any(c[0] == "browser_fill_form" for c in fake_mcp.calls)


async def test_real_run_acts_by_role_and_label(gateway, fake_mcp, profile):
    results = await run_procedure(gateway, draft(GOOD), profile)
    assert all(r.ok for r in results)
    assert fake_mcp.page.find("e11").selected == "Pune" and fake_mcp.page.find("e13").checked


async def test_learned_skill_cannot_submit(gateway, fake_mcp, profile):
    steps = [ProcedureStep(action="click", role="button", label="Submit Application")]
    results = await run_procedure(gateway, draft(steps), profile)
    assert not results[0].ok and "submit" in results[0].detail
    assert "Test submission successful" not in fake_mcp.page.texts


async def test_missing_target_and_missing_input_fail_closed(gateway, profile):
    r1 = await run_procedure(gateway, draft([ProcedureStep(action="check", role="checkbox", label="Golang")]), profile)
    assert not r1[0].ok and "0 matches" in r1[0].detail
    r2 = await run_procedure(gateway, draft([ProcedureStep(action="fill", role="textbox", label="Notice Period",
                                                           value_source="user_input", value_key="notice")]), profile)
    assert not r2[0].ok and "needs your input" in r2[0].detail


def test_lifecycle(pg):
    sid, v = save_draft(pg, "127.0.0.1", draft(GOOD))
    assert (v, get_skill(pg, sid)["status"]) == (1, "draft")
    assert list_skills(pg, usable_only=True) == []
    with pytest.raises(SkillError):
        confirm_and_validate(pg, sid, dry_run_ok=False)
    assert confirm_and_validate(pg, sid, dry_run_ok=True) == "validated"
    assert record_run(pg, sid, True, {}) == "validated"
    assert record_run(pg, sid, True, {}) == "trusted"
    assert record_run(pg, sid, False, {"step": 1}) == "validated"
    sid2, v2 = save_draft(pg, "127.0.0.1", draft(GOOD))
    assert sid2 == sid and v2 == 2 and get_skill(pg, sid)["status"] == "draft"
