"""Procedural skill memory (memory B): how to operate a website.

Lifecycle: draft (learned, unconfirmed) -> validated (user confirmed it and a
dry run found every target on the page) -> trusted (two successful real runs)
-> retired. Only validated or trusted skills are offered for reuse; a failed
run of a trusted skill drops it back to validated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from app.browser.gateway import BrowserGateway
from app.browser.policy import looks_like_submit
from app.browser.snapshot import PageSnapshot
from app.core.errors import AgentError
from app.forms.classifier import normalize_label
from app.llm.tasks import ProcedureDraft
from app.profile.models import CandidateProfile, FactKey

TRUST_AFTER_RUNS = 2


class SkillError(AgentError):
    code = "skill_error"


def save_draft(conn: psycopg.Connection, domain: str, draft: ProcedureDraft, confidence: float = 0.5) -> tuple[int, int]:
    with conn.transaction():
        row = conn.execute("SELECT id, current_version FROM skills WHERE name = %s", (draft.name,)).fetchone()
        if row:
            skill_id, version = row["id"], row["current_version"] + 1
            conn.execute("UPDATE skills SET current_version = %s, status = 'draft', purpose = %s WHERE id = %s",
                         (version, draft.purpose, skill_id))
        else:
            skill_id = conn.execute(
                "INSERT INTO skills (name, domain, purpose, status) VALUES (%s, %s, %s, 'draft') RETURNING id",
                (draft.name, domain, draft.purpose)).fetchone()["id"]
            version = 1
        conn.execute("INSERT INTO skill_versions (skill_id, version, procedure, confidence) VALUES (%s, %s, %s, %s)",
                     (skill_id, version, Jsonb(draft.model_dump()), confidence))
    return skill_id, version


def get_skill(conn: psycopg.Connection, skill_id: int) -> dict[str, Any]:
    row = conn.execute(
        """SELECT s.*, v.procedure, v.confidence, v.validated_at FROM skills s
           JOIN skill_versions v ON v.skill_id = s.id AND v.version = s.current_version WHERE s.id = %s""",
        (skill_id,)).fetchone()
    if not row:
        raise SkillError("No such skill", detail={"id": skill_id})
    return row


def list_skills(conn: psycopg.Connection, domain: str | None = None, *, usable_only: bool = False) -> list[dict]:
    rows = conn.execute(
        """SELECT s.id, s.name, s.domain, s.purpose, s.status, s.current_version,
                  (SELECT count(*) FROM skill_runs r WHERE r.skill_id = s.id AND r.ok) AS ok_runs,
                  (SELECT count(*) FROM skill_runs r WHERE r.skill_id = s.id AND NOT r.ok) AS failed_runs
           FROM skills s WHERE (%s::text IS NULL OR s.domain = %s) ORDER BY s.domain, s.name""",
        (domain, domain)).fetchall()
    return [r for r in rows if not usable_only or r["status"] in ("validated", "trusted")]


def record_run(conn: psycopg.Connection, skill_id: int, ok: bool, detail: dict[str, Any]) -> str:
    skill = get_skill(conn, skill_id)
    with conn.transaction():
        conn.execute("INSERT INTO skill_runs (skill_id, version, ok, detail) VALUES (%s, %s, %s, %s)",
                     (skill_id, skill["current_version"], ok, Jsonb(detail)))
        ok_runs = conn.execute("SELECT count(*) AS n FROM skill_runs WHERE skill_id = %s AND version = %s AND ok",
                               (skill_id, skill["current_version"])).fetchone()["n"]
        status = skill["status"]
        if not ok and status == "trusted":
            status = "validated"
        elif ok and status == "validated" and ok_runs >= TRUST_AFTER_RUNS:
            status = "trusted"
        conn.execute("UPDATE skills SET status = %s WHERE id = %s", (status, skill_id))
    return status


def confirm_and_validate(conn: psycopg.Connection, skill_id: int, dry_run_ok: bool) -> str:
    """The user confirmed the procedure; a passing dry run makes it usable."""
    skill = get_skill(conn, skill_id)
    if skill["status"] != "draft":
        return skill["status"]
    if not dry_run_ok:
        raise SkillError("Dry run failed; the procedure stays a draft")
    with conn.transaction():
        conn.execute("UPDATE skills SET status = 'validated' WHERE id = %s", (skill_id,))
        conn.execute("UPDATE skill_versions SET validated_at = now() WHERE skill_id = %s AND version = %s",
                     (skill_id, skill["current_version"]))
    return "validated"


def retire(conn: psycopg.Connection, skill_id: int) -> None:
    conn.execute("UPDATE skills SET status = 'retired' WHERE id = %s", (skill_id,))
    conn.commit()


# ----------------------------------------------------------------------------- execution


@dataclass
class StepResult:
    index: int
    ok: bool
    detail: str


def _find(snap: PageSnapshot, role: str, label: str) -> list:
    want = normalize_label(label)
    return [n for n in snap.nodes() if n.ref and n.role == role and normalize_label(n.name) == want]


async def run_procedure(gateway: BrowserGateway, procedure: ProcedureDraft, profile: CandidateProfile, *,
                        user_inputs: dict[str, str] | None = None, dry_run: bool = False) -> list[StepResult]:
    """Execute (or, with dry_run, only resolve) a procedure step by step.

    Targets are found by role and accessible name in a fresh snapshot, never by
    position. Exactly one match is required. Submit-like clicks are refused by
    the gateway, so a learned skill can never submit an application.
    """
    results: list[StepResult] = []
    inputs = user_inputs or {}
    for i, step in enumerate(procedure.steps):
        snap = await gateway.snapshot()
        if step.action == "wait_for_text":
            ok = normalize_label(step.label) in normalize_label(snap.text_content())
            results.append(StepResult(i, ok, "text present" if ok else f"text {step.label!r} not on page"))
            if not ok:
                break
            continue
        if step.action == "navigate_within_site":
            results.append(StepResult(i, False, "navigation steps are not replayed automatically"))
            break
        matches = _find(snap, step.role, step.label)
        if len(matches) != 1:
            results.append(StepResult(i, False, f"{len(matches)} matches for {step.role} {step.label!r}"))
            break
        node = matches[0]
        if step.action == "click" and looks_like_submit(node.name):
            results.append(StepResult(i, False, "procedure tries to submit; refused"))
            break
        value = ""
        if step.value_source == "fact":
            try:
                fact = profile.fillable(FactKey(step.value_key))
            except ValueError:
                fact = None
            if fact is None:
                results.append(StepResult(i, False, f"no verified fact {step.value_key!r}"))
                break
            value = ", ".join(fact.value) if isinstance(fact.value, list) else str(fact.value)
        elif step.value_source == "user_input":
            if step.value_key not in inputs:
                results.append(StepResult(i, False, f"needs your input for {step.value_key!r}"))
                break
            value = inputs[step.value_key]
        elif step.value_source == "literal_option":
            value = step.value_key
        if dry_run:
            results.append(StepResult(i, True, f"found {step.role} {step.label!r}"))
            continue
        if step.action == "click":
            await gateway.click(node.ref, node.name)
        elif step.action in {"fill", "select", "check", "uncheck"}:
            field_type = {"fill": "textbox", "select": "combobox"}.get(step.action, "checkbox")
            fill_value = {"check": "true", "uncheck": "false"}.get(step.action, value)
            await gateway.fill_fields([{"target": node.ref, "name": node.name, "type": field_type, "value": fill_value}])
        else:
            results.append(StepResult(i, False, f"action {step.action} needs the workflow (e.g. upload)"))
            break
        results.append(StepResult(i, True, f"{step.action} {step.label!r}"))
    return results
