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

import re

from app.browser.gateway import BrowserGateway
from app.browser.policy import looks_like_submit
from app.browser.snapshot import PageSnapshot
from app.core.errors import AgentError
from app.forms.classifier import _CREDENTIAL, _DECLARATION, normalize_label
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


# ----------------------------------------------------------------------------- what a skill may do

# A learned skill gets past an obstacle on a site (a cookie wall, a "how did you hear about us" step).
# It never submits, signs in, or ticks a declaration: those are the user's, every time.
_SIGN_IN = re.compile(r"\b(sign ?in|log ?in|sign ?up|register|create (an )?account|forgot password|continue with (google|microsoft|apple|linkedin))\b")
_SAFE_ACTIONS = frozenset({"click", "fill", "select", "check", "uncheck", "wait_for_text"})


def unsafe_step(step: Any) -> str | None:
    """Why a skill may not take this step, or None."""
    label = normalize_label(step.label)
    if step.action not in _SAFE_ACTIONS:
        return f"{step.action} steps are left to you"
    if step.action == "click" and looks_like_submit(step.label):
        return f"pressing {step.label!r} may submit"
    if _SIGN_IN.search(label):
        return f"{step.label!r} is a sign-in step"
    if _CREDENTIAL.search(label):
        return f"{step.label!r} is a password or code"
    if _DECLARATION.search(label) and step.action in {"check", "click", "select"}:
        return f"{step.label!r} is a declaration only you may make"
    return None


def unsafe_steps(draft: ProcedureDraft) -> list[str]:
    return [why for s in draft.steps if (why := unsafe_step(s))]


def useful(draft: ProcedureDraft) -> bool:
    """Something worth keeping: at least one step that does something, none that a skill may not do."""
    return any(s.action != "wait_for_text" for s in draft.steps) and not unsafe_steps(draft)


def describe(draft: ProcedureDraft) -> list[str]:
    """The steps in plain words, for the user to keep or forget."""
    out = []
    for s in draft.steps:
        what = s.value_key.replace("_", " ")
        if s.action == "click":
            out.append(f"Press \u201c{s.label}\u201d")
        elif s.action == "fill":
            out.append(f"Type your {what} in \u201c{s.label}\u201d" if s.value_source == "fact"
                       else f"Type what you give me for {what} in \u201c{s.label}\u201d")
        elif s.action == "select":
            out.append(f"Choose \u201c{s.value_key}\u201d in \u201c{s.label}\u201d" if s.value_source == "literal_option"
                       else f"Choose your {what} in \u201c{s.label}\u201d")
        elif s.action in {"check", "uncheck"}:
            out.append(f"{'Tick' if s.action == 'check' else 'Untick'} \u201c{s.label}\u201d")
        elif s.action == "wait_for_text":
            out.append(f"Wait for \u201c{s.label}\u201d")
        else:
            out.append(f"{s.action} \u201c{s.label}\u201d")
    return out


def keep(conn: psycopg.Connection, skill_id: int, obstacle: dict[str, Any]) -> str:
    """The user pressed Keep. Usable from now on, if every step is one a skill may take."""
    skill = get_skill(conn, skill_id)
    draft = ProcedureDraft.model_validate(skill["procedure"])
    if problems := unsafe_steps(draft):
        raise SkillError("This can't be kept: " + "; ".join(problems))
    with conn.transaction():
        conn.execute("UPDATE skills SET status = 'validated', obstacle = %s WHERE id = %s AND status = 'draft'",
                     (Jsonb(obstacle), skill_id))
        conn.execute("UPDATE skill_versions SET validated_at = now() WHERE skill_id = %s AND version = %s",
                     (skill_id, skill["current_version"]))
    return get_skill(conn, skill_id)["status"]


def forget(conn: psycopg.Connection, skill_id: int) -> None:
    """The user pressed Forget: never offered or used again."""
    retire(conn, skill_id)


def find_for(conn: psycopg.Connection, host: str, step: str, labels: list[str]) -> list[dict[str, Any]]:
    """Kept skills for the same obstacle on the same site: the same step, or one of the same questions.
    Trusted ones first."""
    want = {normalize_label(x) for x in labels if x}
    rows = conn.execute(
        """SELECT s.id, s.name, s.domain, s.purpose, s.status, s.obstacle, v.procedure FROM skills s
           JOIN skill_versions v ON v.skill_id = s.id AND v.version = s.current_version
           WHERE s.domain = %s AND s.status IN ('validated', 'trusted') ORDER BY s.status = 'trusted' DESC, s.id""",
        (host,)).fetchall()
    out = []
    for r in rows:
        ob = r["obstacle"] or {}
        if ob.get("step") == step or want & {normalize_label(x) for x in ob.get("labels", [])}:
            out.append(r)
    return out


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
        if why := unsafe_step(step):  # checked again at run time: a stored skill may be older than the rules
            results.append(StepResult(i, False, f"refused: {why}"))
            break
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
