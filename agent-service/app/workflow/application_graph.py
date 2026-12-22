"""LangGraph workflow for one application form.

Graph (every arrow is an explicit state transition)::

    open_page -> fill_known -> route
        route -> ask_user        (required fields we cannot answer, or sensitive values)
        route -> review          (nothing blocking)
    ask_user -> apply_answers -> fill_known
    review   -> submit | cancelled
    submit   -> done | unconfirmed

Rules this graph enforces:

* ``ask_user`` and ``review`` contain nothing but ``interrupt()``. LangGraph
  re-runs a node from its first line on resume, so a browser action placed
  before an interrupt in the same node would run twice.
* Submission requires the resume value ``{"approve": true, "nonce": ...}``
  where the nonce is the one shown in the review interrupt. A stale or
  replayed approval is refused.
* Resume with a non-empty dict, e.g. ``{"answers": {}}`` after the user acted
  in the browser. LangGraph reads an empty dict passed to ``Command(resume=...)``
  as a map of interrupt ids, so ``{}`` resumes nothing and the same question
  comes back. (Found by test_full_flow_with_handoff_and_approval.)
* The browser gateway is injected, never stored in state, so checkpoints stay
  serializable and contain no live handles.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Literal, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.browser.gateway import Approval, BrowserGateway
from app.browser.policy import looks_like_submit
from app.forms.classifier import FieldKind, classify
from app.forms.engine import fill_known_fields
from app.forms.planner import FillAction, Outcome
from app.profile.models import CandidateProfile

_CONFIRMATION = re.compile(r"\b(thank you for applying|application (was )?(submitted|received)|submission successful|successfully (applied|submitted))\b", re.I)

MAX_FILL_ROUNDS = 3
_USER_ONLY_KINDS = frozenset({FieldKind.CREDENTIAL, FieldKind.DECLARATION, FieldKind.PROTECTED_ATTRIBUTE})


class Question(TypedDict):
    ref: str
    label: str
    role: str
    options: list[str]
    outcome: str
    reason: str
    proposed: str | None


class ApplicationState(TypedDict, total=False):
    task_id: str
    url: str
    status: str
    rounds: int
    questions: list[Question]
    answers: dict[str, str]  # ref -> value approved or typed by the user
    filled: list[dict[str, str]]
    mismatches: list[dict[str, Any]]
    submit_ref: str | None
    submit_label: str | None
    page_url: str | None
    review_nonce: str | None
    events: list[dict[str, Any]]


def _event(state: ApplicationState, kind: str, **data: Any) -> list[dict[str, Any]]:
    return [*state.get("events", []), {"kind": kind, **data}]


def build_application_graph(
    gateway: BrowserGateway,
    profile: CandidateProfile,
    checkpointer: BaseCheckpointSaver,
):
    async def open_page(state: ApplicationState) -> ApplicationState:
        await gateway.navigate(state["url"])
        return {"status": "opened", "rounds": 0, "answers": {}, "events": _event(state, "opened", url=state["url"])}

    async def fill_known(state: ApplicationState) -> ApplicationState:
        snap_fields = {}
        answered: list[FillAction] = []
        refused: list[str] = []
        if state.get("answers"):
            snap = await gateway.snapshot()
            snap_fields = {f.ref: f for f in snap.form_fields()}
            for ref, value in state["answers"].items():
                f = snap_fields.get(ref)
                if f is None or f.disabled:
                    continue
                if classify(f).kind in _USER_ONLY_KINDS:
                    # Declarations, credentials and protected attributes are
                    # entered by the user in the browser, never relayed through us.
                    refused.append(ref)
                    continue
                field_type = {"spinbutton": "textbox", "searchbox": "textbox", "listbox": "combobox",
                              "switch": "checkbox"}.get(f.role, f.role)
                answered.append(FillAction(ref, f.label, field_type, value, None, "user:this_application"))

        report = await fill_known_fields(gateway, profile, extra_actions=answered)
        answered_refs = set(state.get("answers", {}))
        questions: list[Question] = []
        for d in report.plan.decisions:
            if d.field.ref in answered_refs and d.field.ref not in refused:
                continue
            if d.outcome is Outcome.USER_ONLY and (d.field.checked is True or d.field.value):
                continue  # the user already did it in the browser
            waiting = d.outcome in {Outcome.NEEDS_USER, Outcome.USER_ONLY, Outcome.NEEDS_APPROVAL,
                                    Outcome.NEEDS_GENERATION, Outcome.UPLOAD}
            if waiting and (d.field.required or d.outcome is Outcome.NEEDS_APPROVAL):
                questions.append(Question(ref=d.field.ref, label=d.field.label, role=d.field.role,
                                          options=list(d.field.options), outcome=d.outcome.value, reason=d.reason,
                                          proposed=d.action.value if d.action else None))
        for m in report.mismatches:
            questions.append(Question(ref=m.action.ref, label=m.action.label, role=m.action.field_type, options=[],
                                      outcome="verification_failed", reason=m.reason, proposed=m.action.value))

        snap = report.snapshot
        buttons = [n for n in snap.nodes() if n.role == "button" and n.ref and looks_like_submit(n.name)] if snap else []
        return {
            "status": "filled",
            "rounds": state.get("rounds", 0) + 1,
            "questions": questions,
            # Accumulated across rounds so the review shows everything the agent typed.
            "filled": list({**{f["ref"]: f for f in state.get("filled", [])},
                            **{a.ref: {"ref": a.ref, "label": a.label, "value": a.value, "source": a.source}
                               for a in report.filled}}.values()),
            "mismatches": [{"ref": m.action.ref, "observed": m.observed, "reason": m.reason} for m in report.mismatches],
            "submit_ref": buttons[0].ref if len(buttons) == 1 else None,
            "submit_label": buttons[0].name if len(buttons) == 1 else None,
            "page_url": snap.url if snap else None,
            "events": _event(state, "filled", filled=len(report.filled), questions=len(questions), refused=refused,
                             browser_calls=report.browser_calls, llm_calls=report.llm_calls,
                             seconds=round(report.seconds, 3)),
        }

    def route(state: ApplicationState) -> Literal["ask_user", "review", "stuck"]:
        if state.get("questions"):
            return "stuck" if state.get("rounds", 0) >= MAX_FILL_ROUNDS else "ask_user"
        return "review"

    def ask_user(state: ApplicationState) -> ApplicationState:
        # Nothing but the interrupt: this node re-runs on resume.
        reply = interrupt({"kind": "needs_input", "task_id": state["task_id"], "questions": state["questions"]})
        return {"status": "answered", "answers": {**state.get("answers", {}), **(reply or {}).get("answers", {})}}

    def apply_answers(state: ApplicationState) -> ApplicationState:
        return {"events": _event(state, "answers_received", refs=sorted(state.get("answers", {})))}

    def prepare_review(state: ApplicationState) -> ApplicationState:
        return {"review_nonce": uuid.uuid4().hex, "status": "awaiting_approval"}

    def review(state: ApplicationState) -> ApplicationState:
        reply = interrupt({
            "kind": "approve_submit",
            "task_id": state["task_id"],
            "page_url": state.get("page_url"),
            "submit_label": state.get("submit_label"),
            "filled": state.get("filled", []),
            "nonce": state.get("review_nonce"),
        })
        approved = bool(reply and reply.get("approve") is True and reply.get("nonce") == state.get("review_nonce"))
        return {"status": "approved" if approved else "cancelled",
                "events": _event(state, "review", approved=approved)}

    def after_review(state: ApplicationState) -> Literal["submit", "cancelled"]:
        return "submit" if state.get("status") == "approved" and state.get("submit_ref") else "cancelled"

    async def submit(state: ApplicationState) -> ApplicationState:
        approval = Approval(task_id=state["task_id"], page_url=state.get("page_url"), target_ref=state["submit_ref"],
                            nonce=state["review_nonce"])
        await gateway.snapshot()  # the approval is checked against the live page
        await gateway.submit(state["submit_ref"], state.get("submit_label") or "Submit", approval)
        after = await gateway.snapshot()
        confirmed = bool(_CONFIRMATION.search(after.text_content()))
        status = "submitted" if confirmed else "submitted_unconfirmed"
        return {"status": status, "events": _event(state, status, page_url=after.url)}

    def cancelled(state: ApplicationState) -> ApplicationState:
        reason = "no single submit button found" if state.get("status") == "approved" else "not approved"
        return {"status": "cancelled", "events": _event(state, "cancelled", reason=reason)}

    def stuck(state: ApplicationState) -> ApplicationState:
        return {"status": "stuck", "events": _event(state, "stuck", questions=len(state.get("questions", [])))}

    g = StateGraph(ApplicationState)
    g.add_node("open_page", open_page)
    g.add_node("fill_known", fill_known)
    g.add_node("ask_user", ask_user)
    g.add_node("apply_answers", apply_answers)
    g.add_node("prepare_review", prepare_review)
    g.add_node("review", review)
    g.add_node("submit", submit)
    g.add_node("cancelled", cancelled)
    g.add_node("stuck", stuck)

    g.add_edge(START, "open_page")
    g.add_edge("open_page", "fill_known")
    g.add_conditional_edges("fill_known", route, {"ask_user": "ask_user", "review": "prepare_review", "stuck": "stuck"})
    g.add_edge("ask_user", "apply_answers")
    g.add_edge("apply_answers", "fill_known")
    g.add_edge("prepare_review", "review")
    g.add_conditional_edges("review", after_review, {"submit": "submit", "cancelled": "cancelled"})
    g.add_edge("submit", END)
    g.add_edge("cancelled", END)
    g.add_edge("stuck", END)
    return g.compile(checkpointer=checkpointer)
