"""LangGraph workflow for one application form.

Graph (every arrow is an explicit state transition)::

    open_page -> fill_known -> route
        route -> ask_user  -> learn -> fill_known     (questions left, or the user took control)
        route -> prepare_review -> review -> submit | cancelled
        route -> stuck                                 (MAX_FILL_ROUNDS rounds in a row that changed nothing)
    open_page -> duplicate                             (the tracker already has this job)

What happens in ``fill_known`` each round, cheapest first:

1. Snapshot + harness field inventory (one console read).
2. Rule-based plan; inventory hints for unlabelled fields.
3. Qwen, once per field ever, for fields the rules leave UNKNOWN (one batched call).
4. Open questions: an approved answer if one exists, else RAG + Qwen + grounding check.
5. Resume upload into the matching file control, verified from the inventory.
6. One batch fill, fresh snapshot, verify, one retry.
7. Mirage only when unlabelled fields are still unknown, as evidence for the user.

Rules this graph enforces:

* ``ask_user`` and ``review`` contain nothing but ``interrupt()``. LangGraph
  re-runs a node from its first line on resume, so a browser action placed
  before an interrupt in the same node would run twice.
* Resume with a non-empty dict, e.g. ``{"answers": {}}`` after the user acted
  in the browser. LangGraph reads an empty dict passed to ``Command(resume=...)``
  as a map of interrupt ids, so ``{}`` resumes nothing and the same question
  comes back.
* Submission requires ``{"approve": true, "nonce": ...}`` with the nonce from
  the review interrupt. A stale or replayed approval is refused.
* The gateway, database connection and models are injected, never stored in
  state, so checkpoints stay serializable.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import shutil
import re
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal, TypedDict
from urllib.parse import urlsplit

import psycopg
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from psycopg.types.json import Jsonb

from app.browser.gateway import IN_WORKFLOW, Approval, BrowserGateway, attached_files, review_digest
from app.browser.observer import actions_between, newer, parse_console
from app.browser import steps
from app.browser.own_chrome import OwnChrome
from app.browser.policy import check_apply_allowed, check_url, looks_like_submit
from app.browser.steps import step_of
from app.llm.resume_answers import ACHIEVEMENTS, experience_answer, motivation_answer, question_kind
from app.browser.snapshot import FIELD_ROLES, FormField, PageSnapshot, field_keys
from app.core.errors import (AgentError, ApprovalRequired, PageChangedSinceReview, PageDidNotLoad, PausedByUser,
                             SubmitAlreadyAttempted, ToolCallFailed)
from app.core import activity
from app.discovery.adapters import GenericAdapter
from app.discovery.boards import FEEDS
from app.forms.answers import follow_up_value, general_question, is_follow_up, may_keep, radio_groups
from app.forms.choices import equivalent_option, match_option, real_options
from app.forms.classifier import FieldKind, agreement, classify, normalize_label, signature
from app.forms.engine import fill_known_fields, fill_these, read_options, usable_fields
from app.forms.inventory import UploadControl, hints_from_inventory, resume_controls, upload_controls, with_markers
from app.forms.planner import FillAction, Hint, JobContext, Outcome, build_plan, section_owner, twins
from app.forms.topics import one_thing, plain, stance
from app.llm.client import LlmClient
from app.llm.pick_choice import named_skills, pick_choice
from app.llm.tasks import ProcedureDraft, classify_unknown_fields, extract_procedure, generate_answer
from app.profile.models import PERSONAL_KEYS, SENSITIVE_KEYS, CandidateProfile, FactKey, with_scheme
from app.profile.history import education_answer, job_and_school
from app.profile.recall import Recalled, recall
from app.profile.store import find_approved_answer, has_approved_answer, list_items
from app.profile.years import years_answer
from app.rag.embed import Embedder
from app.rag.store import retrieve
from app.skills import registry as skills
from app.skills.registry import run_procedure, save_draft
from app.storage import repository as repo
from app.vision.observer import VisionService

log = logging.getLogger(__name__)

_CONFIRMATION = re.compile(r"\b(thank(s| you) for (applying|your (application|interest))|application (was |has been |is )?(successfully )?(submitted|received|sent)|"
                           r"(received|got) your application|submission (was )?successful|successfully (applied|submitted))\b", re.I)
_CONFIRMED_PAGE = re.compile(r"/(thanks|thank[-_]you|confirmation|submitted|success)/?$", re.I)
SEND_LOOKS, SEND_PAUSE = 60, 0.35  # a site can take a while to answer, and its human check opens a moment after the click
WRONG_LOOKS = 6  # boxes a page marks as wrong count only after this many looks: some are red for a moment while it sends
# After send, some sites mail a code to make sure the address is the applicant's (Greenhouse, when its bot check isn't sure).
_CODE_ASKED = re.compile(r"\b(?:security|verification|confirmation|one[- ]time|\d+[- ](?:digit|character)) (?:code|passcode)\b|\benter (?:the|your) code\b|"
                         r"\bcode (?:was |has been |we )?(?:just )?(?:sent|e?-?mailed)\b", re.I)
# What a site says when it won't take an application from a browser that says it is automated: Lever, then Ashby.
_NOT_FROM_HERE = re.compile(r"\berror verifying your application\b|\bflagged as (?:possible |potential )?spam\b|\b(?:automated|suspicious) (?:activity|submission|application)s?\b|"
                            r"\b(?:couldn.t|could not|unable to) verify (?:that )?you(?:.re| are) (?:a )?human\b", re.I)
AFTER_SEND = frozenset({"human_check", "site_code", "site_unclear"})  # send was pressed once, and the user is asked to finish it
OVER_AFTER_SEND = frozenset({"submitted", "submitted_unconfirmed", "refused_by_site", "not_sent"})
FROM_HERE = "from here"  # the user's answer to that: send it from the agent's browser instead
IN_YOUR_CHROME = "own_chrome"  # the form waits in the user's own Chrome, where the user presses Submit

MAX_FILL_ROUNDS = 4
# Where the user does what only they may do. The harness puts the "Agent browser" badge on every page there.
AGENT_WINDOW = ("the separate Chrome window this app opened for applying (not your usual browser); "
                "every page in it shows 'Agent browser' at the bottom-left")
SUGGESTED = "your answer on an earlier form, for another company; check it is true for this one"
AGREED = "user:agreed_on_review"
FROM_DATES = "dates: your jobs and dated projects"  # not "picked:", so it is worked out anew next time instead of remembered
MAX_STEPS = 10  # "Next" pages in one multi-step form
_SEVERAL = re.compile(r"\ball that apply\b|\bselect all\b|\bcheck all\b|\bchoose all\b", re.I)
_NEXT = re.compile(r"^(next|next step|continue|save (and|&) continue|save (and|&) next|proceed)\b", re.I)
MAX_GENERATED_PER_ROUND = 3
# Answered by the user's own press or words in the panel. A consent is given with the press that sends, on the
# review that shows its whole text, and never kept. A personal answer (gender, ethnicity) is kept when the user says
# so, and never worked out by the app. A password or code is not among them: it stays in the browser.
_DECLARED_KINDS = {FieldKind.DECLARATION: "declaration", FieldKind.PROTECTED_ATTRIBUTE: "personal"}
_USER_ONLY_KINDS = frozenset({FieldKind.CREDENTIAL, FieldKind.DECLARATION, FieldKind.PROTECTED_ATTRIBUTE})
_FACT_VALUES = {k.value: k for k in FactKey}


@dataclass
class Services:
    llm: LlmClient | None = None
    conn: psycopg.Connection | None = None
    embedder: Embedder | None = None
    vision: VisionService | None = None
    screenshot_dir: Path | None = None
    answer_style: str = ""
    # Ask the model what boxes with unfamiliar labels mean. On the laptop it took 25 seconds and got 3 of 8
    # right, so the app asks the user instead, once, and remembers the answer.
    guess_fields: bool = True
    # For sites that take no application from the agent's browser: the form goes to the user's own Chrome (own_chrome.py).
    own: OwnChrome | None = None


class Question(TypedDict, total=False):
    ref: str
    key: str  # stable field identity (frame, section, group, role, label, position); answers are stored by it
    label: str
    role: str
    options: list[str]
    outcome: str
    reason: str
    proposed: str | None
    claims: list[dict[str, Any]]  # confirm_generated: each sentence with its sources
    tell: bool  # the reason is news to the user ("this box only takes a number"), so the panel shows it
    saved: str | None  # what the profile holds for this, when it isn't among the form's choices; an answer here doesn't replace it
    kind: str  # user_only: "declaration" and "personal" can be answered in the panel, "credential" never


class ApplicationState(TypedDict, total=False):
    task_id: str
    url: str
    job_id: int | None
    company: str
    title: str
    resume_document_id: int | None
    resume_path: str | None
    resume_label: str | None
    resume_ordered: bool  # the attached file is the resume put in order for this job, same words
    resume_filename: str | None  # what the employer sees; the store keeps files under content hashes
    status: str
    rounds: int  # fill rounds in a row that changed nothing
    round_mark: str
    fill_round: int
    questions: list[Question]
    declared: dict[str, str]  # the user's own consents and personal answers, for this application only
    to_agree: list[dict[str, Any]]  # what the form wants agreed to: shown whole on the review, put on the form after the press that sends
    by_hand: list[str]  # statements the app couldn't put on the form: asked about instead
    checks: dict[str, str]  # field key -> why the user should look at it on the review
    settled: dict[str, list[Any]]  # dropdown's field key -> [the value it was filled for, what it showed then]
    choices: dict[str, list[str]]  # what each dropdown offers, read once
    answers: dict[str, str]  # keyed by stable field identity, not by ref: refs change when a page re-renders
    steps: int
    next_ref: str | None
    step_signature: str | None
    visited_steps: list[str]  # signatures of steps the agent pressed Next on; never pressed twice
    next_step_key: list[str] | None  # [host, step] of this round's Next control (see app/browser/steps.py)
    next_blocked: dict[str, str]  # step signature -> what the barrier stopped when Next was pressed there
    approved_next: list[dict]  # confirm_next questions the user just answered "next"
    attached_now: list[str] | None  # file names the page shows attached when the review was prepared
    next_label: str | None
    empty: list[dict[str, Any]]
    on_page: list[dict[str, Any]]
    hints: dict[str, str]
    hinted_by_model: list[str]
    tried_model: list[str]
    generated: dict[str, dict[str, Any]]
    uploaded_file: str | None
    filled: list[dict[str, str]]
    mismatches: list[dict[str, Any]]
    submit_ref: str | None
    submit_label: str | None
    page_url: str | None
    page_heading: str | None
    review_digest: str | None
    review_nonce: str | None
    sent_from: str  # the page's text just before send was pressed, to see what is new after it
    site_said: str  # what the site's page said after send, when it wasn't clear or was a refusal
    reloads: int  # how often the page was loaded again because its upload got stuck
    own_boxes: list[dict[str, Any]]  # the finished form by the names of its boxes, for the user's own Chrome
    from_here: bool  # the user wants this one sent from the agent's browser
    handoff: dict[str, Any] | None
    after_control: bool  # the user just gave the agent's browser back: keep what they changed
    current_step: str  # path|heading of the page being filled; a learned skill is tied to it
    notes: list[str]  # what the agent did by itself since the user last looked (shown with the next question or review)
    skills_done: list[str]  # "<skill id>@<step>": offered or run on this step already, never twice
    learned_skill: dict[str, Any] | None
    visual: dict[str, Any] | None
    events: list[dict[str, Any]]


def _event(state: ApplicationState, kind: str, **data: Any) -> list[dict[str, Any]]:
    return [*state.get("events", []), {"kind": kind, **data}]


def _hint_objects(raw: dict[str, str]) -> dict[str, Hint]:
    return {ref: _FACT_VALUES.get(v, v) for ref, v in raw.items()}


def outgoing_copy(stored: Path, upload_root: Path, task_id: str, name: str | None) -> Path:
    """A copy of the stored resume under a human file name, inside the upload root.

    The store names files by content hash, which is what an employer would
    otherwise receive. The copy lives in ``<upload_root>/outgoing/<task>/`` so
    the upload policy and Playwright MCP's file-access root both still apply.
    """
    stem = re.sub(r"[^A-Za-z0-9 ._()-]+", " ", Path(name or "Resume").stem).strip(" .") or "Resume"
    stem = re.sub(r"\s+", " ", stem)[:80]
    target_dir = upload_root / "outgoing" / re.sub(r"[^A-Za-z0-9_-]", "", task_id)[:64]
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{stem}{stored.suffix.lower()}"
    if not target.exists() or target.read_bytes() != stored.read_bytes():
        shutil.copyfile(stored, target)
    return target


def _text_of(node) -> str:
    return " ".join(x for x in (node.name, node.value, *node.texts) if x).strip()


def _clickable(node) -> bool:
    return bool(node.ref) and (node.role in {"button", "link"} or node.pointer)


_LANDMARK_ROLES = frozenset({"contentinfo", "banner", "navigation", "complementary", "search"})


def _landmark_refs(snap: PageSnapshot) -> set[str]:
    """Refs inside the page's footer, header, navigation, sidebars and search: not the application form."""
    out: set[str] = set()

    def visit(node, inside: bool) -> None:
        inside = inside or node.role in _LANDMARK_ROLES
        if inside and node.ref:
            out.add(node.ref)
        for c in node.children:
            visit(c, inside)

    for root in snap.roots:
        visit(root, False)
    return out


def _application_form(harness) -> int | None:
    """The form (document.forms index) holding most of the page's fields, per the harness."""
    if harness is None:
        return None
    counts: dict[int, int] = {}
    for f in harness.inventory:
        if f.form >= 0 and f.type not in {"hidden", "submit", "button"}:
            counts[f.form] = counts.get(f.form, 0) + 1
    return max(counts, key=counts.get) if counts else None


def _choose_submit(snap: PageSnapshot, harness=None, relevant: set[str] | None = None):
    """The one control that submits the form the agent filled, or None.

    - Sites put an "Apply" button above the form that only scrolls to it, and a
      newsletter box or feedback form below it. So the submit control is a
      submit-like control after the last field that belongs to the application
      (one the agent filled, a required one, or one with a value) and before
      the next field after that; footers, headers, navigation and sidebars
      don't count.
    - With the harness, only a control in the same <form> as most fields counts.
    - If several still qualify, the one that says "submit"; if still several, none.
    """
    nodes = list(snap.nodes())
    outside = _landmark_refs(snap)
    fields = [i for i, n in enumerate(nodes) if n.role in FIELD_ROLES and n.ref and n.ref not in outside]
    anchors = [i for i in fields if relevant is None or nodes[i].ref in relevant] or fields
    anchor = anchors[-1] if anchors else -1
    after = next((i for i, n in enumerate(nodes) if i > anchor and n.role in FIELD_ROLES and n.ref), len(nodes))

    def submits(lo: int, hi: int):
        return [n for i, n in enumerate(nodes) if lo < i < hi and _clickable(n) and n.ref not in outside
                and looks_like_submit(_text_of(n))]

    candidates = submits(anchor, after) or submits(anchor, len(nodes))
    form = _application_form(harness)
    if form is not None and harness.controls:
        same_form = [n for n in candidates if any(c.form == form and normalize_label(c.label) == normalize_label(_text_of(n))
                                                  for c in harness.controls)]
        candidates = same_form or candidates
    if len(candidates) > 1:
        candidates = [n for n in candidates if re.search(r"\bsubmit\b", _text_of(n), re.I)] or candidates
    return candidates[0] if len(candidates) == 1 else None


def _choose_next(snap: PageSnapshot):
    outside = _landmark_refs(snap)
    hits = [n for n in snap.nodes() if _clickable(n) and n.role != "link" and _NEXT.match(_text_of(n))
            and not looks_like_submit(_text_of(n)) and n.ref not in outside]
    return hits[-1] if len(hits) == 1 or (hits and all(_text_of(h) == _text_of(hits[0]) for h in hits)) else None


def harness_blocks(node, snap: PageSnapshot, harness) -> str | None:
    """A reason not to press this Next-like control even though the user approved it, or None.

    The harness can only block, never permit: reading a handler's source can't prove a
    click won't send (round 4 found six ways). It blocks when it is missing (no send
    barrier then), reports another page, or has positive evidence that the control
    submits: a submit-type button in a form, an inline submit, or a handler that names a
    way of sending. "Unknown" handlers (React, jQuery) don't block an approved press.
    """
    path = urlsplit(snap.url or "").path or "/"
    if harness is None or not harness.controls:
        return "the browser helper isn't running on this page, so nothing would stop it from sending"
    if (harness.inventory_path or "") != path:
        return "the browser helper's report is for another page"
    label = normalize_label(_text_of(node))
    for c in (c for c in harness.controls if normalize_label(c.label) == label):
        if c.inline_submit or c.handlers == "submits" or (c.type in {"submit", "image"} and c.in_form) or \
                (c.tag == "button" and c.type == "" and c.in_form):
            return "the browser helper sees that it can submit the form"
    return None


def step_signature(snap: PageSnapshot) -> str:
    """What makes this step this step: address, headings and the set of fields (not their values)."""
    body = [urlsplit(snap.url or "")._replace(fragment="").geturl(), snap.headings(),
            sorted([f.frame_url or "", f.section or "", f.role, normalize_label(f.label)] for f in snap.form_fields())]
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:24]


def number_in(text: str) -> str | None:
    """The one number in an answer ("60 days" -> "60", "1,5" -> "1.5"), or None when there isn't exactly one."""
    grouped = r"-?(?:\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})+,\d{3})(?:\.\d+)?"  # 10,000 and 12,50,000
    found = re.findall(grouped + r"|-?\d+(?:[.,]\d+)?", text or "")
    if len(found) != 1:
        return None
    n = found[0]
    if re.fullmatch(grouped, n):
        return n.replace(",", "")
    return n.replace(",", ".")    # 1,5 is one and a half


def _values_same(a: Any, b: Any) -> bool:
    return normalize_label(str(a or "")) == normalize_label(str(b or ""))


def host_of(snap: Any) -> str:
    return (urlsplit(getattr(snap, "url", "") or "").hostname or "").lower()


def _users_changes(state: ApplicationState, fields: dict[str, Any], keys: dict[str, str],
                   answers: dict[str, Any], planned: dict[str, str] | None = None) -> dict[str, str]:
    """After the user had control of the agent's browser: what they typed or changed on the page.

    A value that differs from what the agent typed (or that the agent never typed) is the user's
    answer for this application, so the agent doesn't type over it. Boxes, radio buttons and
    switches are left out: what a tick means is the planner's job, and it never ticks what only the
    user may (declarations, consent). Nothing here is saved to the profile.
    """
    typed_before = {f.get("key"): f.get("value") for f in state.get("filled", [])}
    taken: dict[str, str] = {}
    for ref, f in fields.items():
        if f.role in {"checkbox", "radio", "switch"} or f.disabled or f.frame_url is not None:
            continue
        if classify(f).kind in _USER_ONLY_KINDS:
            continue  # stays on the page as the user left it, never relayed through us
        shown = (f.value or f.display or "").strip()
        key = keys.get(ref)
        own = (typed_before.get(key), answers.get(key), (planned or {}).get(ref))  # the last: from a step cut short
        # A phone's country list shows only "+91" once "India +91" was chosen: that is no change of the user's.
        part = f.role in {"combobox", "listbox"} and any(o and set(re.findall(r"[+\w]+", shown.lower())) <= set(re.findall(r"[+\w]+", str(o).lower())) for o in own)
        if key and shown and not part and not any(_values_same(o, shown) for o in own):
            taken[key] = shown
    return taken


ATTACH_TRIES, ATTACH_PAUSE = 6, 0.6
RELOADS = 2  # so often a page whose upload got stuck is loaded again
_UPLOAD_FAILED = re.compile(r"\b(?:error|failed|cannot|can't|couldn't|could not|undefined|try again)\b", re.I)
ATTACH_LOOK_EVERY, ATTACH_LOOKS, ATTACH_LOOKS_ON_THE_WAY = 0.3, 4, 40  # a page that showed nothing new after these took nothing; else it is on its way


def _did_not_load(after_next: bool) -> Question:
    """The question when the browser shows its own error page instead of the site's page."""
    what = "The site's next page didn't load" if after_next else "The site's page didn't load"
    return Question(ref="", key="page_not_loaded", label=what, role="", options=[], outcome="user_only",
                    reason=(f"{what}. Take control: in {AGENT_WINDOW}, go back or reload the page, or open the step "
                            "you want, then press Continue. I'll read the page again and carry on from there."),
                    proposed=None)


def says_it_arrived(snap: PageSnapshot, before: str) -> bool:
    """Does the page say that the application was received? ``before``: the address of the form."""
    return arrived(snap.text_content(), snap.url, before)


def arrived(text: str, url: str | None, before: str) -> bool:
    return bool(_CONFIRMATION.search(text) or (_path_of(url) != _path_of(before) and _CONFIRMED_PAGE.search(urlsplit(url or "").path)))


def refused_there(text: str) -> str:
    """What the site says when it doesn't take the application, or ""."""
    line = next((x for x in text.splitlines() if _NOT_FROM_HERE.search(x)), "")
    return " ".join(line.split())[:200]


def _after_send(state: "ApplicationState") -> Question:
    """What only the user can do once send was pressed: the site's human check, the code it mailed, or saying if it arrived."""
    if state.get("status") == "site_code":
        return Question(ref="", key="site_code", label="Type the code from your mail", role="", options=[], outcome="user_only", kind="credential", proposed=None,
                        reason=f"{state.get('company') or 'The site'} mailed you a code. Type it on the page in {AGENT_WINDOW} and press Submit there. "
                               "I stay on this form and go on by myself when the site says it arrived")
    if state.get("status") == IN_YOUR_CHROME:
        said = state.get("site_said") or ""
        return Question(ref=IN_YOUR_CHROME, key=IN_YOUR_CHROME, label="Press Submit in your own Chrome", role="", options=[], outcome="user_only", proposed=None,
                        reason=(f"{state.get('company') or 'This company'}'s site didn't take it from the app's browser (\"{said}\")" if said else
                                f"{state.get('company') or 'This company'}'s site takes no applications from the app's browser") + ", so it ends in your own Chrome")
    if state.get("status") == "site_unclear":
        said = state.get("site_said") or ""
        return Question(ref="after_send", key="after_send", label="Did this application go through?", role="radiogroup", options=["Yes", "No"], outcome="needs_user", proposed=None,
                        reason="I pressed send once, and the site didn't say that it arrived. " + (f"The page now says: \"{said}\"" if said else "The page looks the same as before"), tell=True)
    return _human_check(after_submit=True)


def _human_check(after_submit: bool = False) -> Question:
    """The site asks to prove a person is there. Only the user does that, in the agent's browser."""
    then = ("The form was sent once and won't be sent again; I'll read what the site says after the check" if after_submit
            else "I'll carry on from there")
    return Question(ref="", key="human_check", label="The site asks if you're a person", role="", options=[], outcome="user_only",
                    kind="credential", proposed=None,
                    reason=f"Do its check yourself in {AGENT_WINDOW}, then press Continue. {then}")


def _round_mark(questions: list[dict], answers: dict) -> str:
    """What a fill round left open, and what it had to go on; equal marks mean no progress."""
    open_ = sorted((q.get("ref", ""), q.get("label", ""), q.get("outcome", ""), q.get("reason", "")) for q in questions)
    given = sorted((str(k), json.dumps(v, sort_keys=True, default=str)) for k, v in answers.items())
    return hashlib.sha256(json.dumps([open_, given]).encode()).hexdigest()[:16]


def _path_of(url: str | None) -> str:
    parts = urlsplit(url or "")
    return f"{parts.hostname}{parts.path.rstrip('/')}"


def _why_check(state: "ApplicationState", f: dict[str, Any]) -> str:
    """Why this value should be looked at on the review, or "": what the app chose, reused from another company, or is sensitive."""
    if why := state.get("checks", {}).get(f.get("key") or ""):
        return why
    if f["source"].startswith("user:agreed"):
        return ""
    found = classify(FormField(f["ref"], "combobox", f["label"], None, None, None, False, False, False))
    if found.key in SENSITIVE_KEYS or found.key in PERSONAL_KEYS or found.kind is FieldKind.PROTECTED_ATTRIBUTE:
        return "Your saved answer"
    return ""


def _alike(found: Recalled) -> str:
    """What stands beside an answer that is only suggested: which question the user gave it for."""
    return f"your answer to \"{found.question}\"; check that it fits here"


def _why_recalled(found: Recalled, question: str, company: str) -> str:
    """Why a remembered answer should be looked at on the review, or "" when the question has the same words."""
    if general_question(question, company)[1]:
        return SUGGESTED[0].upper() + SUGGESTED[1:]
    return f"Your answer to \"{found.question}\"" if found.how == "meaning" else ""


def _statement(ref: str, key: str, label: str, role: str, value: str, *, done: bool = False) -> dict[str, Any]:
    """One thing the form wants agreed to. ``done``: it already stands on the page that way."""
    return {"ref": ref, "key": key, "label": _plain_label(label), "role": role, "value": value, "done": done}


def _field_type(role: str) -> str:
    return {"spinbutton": "textbox", "searchbox": "textbox", "listbox": "combobox", "switch": "checkbox"}.get(role, role)


def _otherwise(question: str) -> str | None:
    """A list of universities that doesn't have the user's own has an "Other"."""
    return "Other" if one_thing(question) == "school" else None


def _plain_label(text: str) -> str:
    return re.sub(r"\s*[*\u2731]\s*", " ", text).strip()


def _is_empty(f) -> bool:
    if f.role in {"checkbox", "switch"}:
        return False  # an unticked box is a valid answer; required ones are asked about
    if f.role == "radio":
        return False  # radio groups are checked as groups by the planner
    if f.display:  # a custom dropdown showing a chosen value beside its empty input
        return False
    return not (f.value or "").strip() or (f.options and normalize_label(f.value or "") in {"select", "select one",
                                                                                          "choose", "please select"})


def build_application_graph(gateway: BrowserGateway, profile: CandidateProfile, checkpointer: BaseCheckpointSaver,
                            services: Services | None = None):
    svc = services or Services()

    def persist(state: ApplicationState, update: ApplicationState) -> ApplicationState:
        """Mirror status and the newest event into PostgreSQL when a connection is configured."""
        if svc.conn is None or not state.get("job_id"):
            return update
        try:
            if "status" in update:
                repo.set_status(svc.conn, state["task_id"], update["status"])
            if update.get("events"):
                last = update["events"][-1]
                repo.append_event(svc.conn, state["task_id"], last["kind"], {k: v for k, v in last.items() if k != "kind"})
        except psycopg.Error as exc:  # tracking must not break the application in progress
            log.warning("tracker write failed: %s", exc)
            svc.conn.rollback()
        return update

    async def open_page(state: ApplicationState) -> ApplicationState:
        # Check the domain before creating a tracker row. An unapproved domain is the normal
        # first run; leaving a live row behind would make the retry look like a duplicate.
        check_apply_allowed(state["url"])
        check_url(state["url"], gateway.allowed_hosts)
        if svc.conn is not None and state.get("job_id"):
            try:
                repo.start_application(svc.conn, task_id=state["task_id"], job_id=state["job_id"])
                if state.get("resume_document_id"):
                    svc.conn.execute("UPDATE applications SET resume_document_id = %s WHERE task_id = %s",
                                     (state["resume_document_id"], state["task_id"]))
                    svc.conn.commit()
            except repo.DuplicateApplication as exc:
                return {"status": "duplicate", "events": _event(state, "duplicate", detail=exc.detail)}
        try:
            await gateway.navigate(state["url"])
            if gone := await _not_open(state["url"]):
                return persist(state, {"status": "closed", "events": _event(state, "closed", reason=gone)})
        except Exception as exc:
            if svc.conn is not None and state.get("job_id"):
                persist(state, {"status": "failed", "events": _event(state, "failed", step="open_page",
                                                                     error=str(exc)[:300])})
            raise
        return persist(state, {"status": "opened", "rounds": 0, "answers": {}, "declared": {}, "choices": {}, "hints": {}, "hinted_by_model": [],
                               "tried_model": [], "generated": {}, "uploaded_file": None, "handoff": None,
                               "learned_skill": None, "events": _event(state, "opened", url=state["url"])})

    async def _not_open(url: str) -> str | None:
        """Why the page that opened isn't the chosen job's form (closed, or another page), or None."""
        try:
            snap = await gateway.snapshot_when_ready()
        except PageDidNotLoad:
            return None  # asked about in plain words by fill_known
        reader = GenericAdapter()
        return None if reader.detect_blocker(snap) else reader.not_that_job(url, snap)

    def _job(state: ApplicationState) -> JobContext:
        """What is known about this job and the user's employers, for questions that depend on them."""
        row, worked = None, []
        if svc.conn is not None:
            if state.get("job_id"):
                row = svc.conn.execute("SELECT location, source FROM jobs WHERE id = %s", (state["job_id"],)).fetchone()
            worked = [r["organization"] for r in svc.conn.execute(
                "SELECT DISTINCT organization FROM profile_items WHERE kind = 'experience' AND organization <> '' "
                "AND status IN ('verified', 'user_preference')").fetchall()]
        if now := profile.fillable(FactKey.CURRENT_COMPANY):
            worked.append(str(now.value))
        company = state.get("company", "")
        return JobContext(company="" if company.strip().lower() == "unknown" else company, place=(row or {}).get("location") or "",
                          found_by_app=(row or {}).get("source", "").split(":")[0] in FEEDS, employers=tuple(dict.fromkeys(worked)))

    async def _use_skill(skill_id: int, host: str, *, auto: bool) -> str:
        """Run a kept skill with the send barrier armed, and say in plain words what happened."""
        skill = await asyncio.to_thread(skills.get_skill, svc.conn, skill_id)
        draft = ProcedureDraft.model_validate(skill["procedure"])
        what = skill["purpose"] or skill["name"].replace("_", " ")
        before = await gateway.blocked_sends()
        if not await gateway.arm_barrier():
            return f"I didn't use what I learned on {host} ({what}): the browser helper couldn't make sure it sends nothing."
        results = await run_procedure(gateway, draft, profile)
        stopped = newer(before, await gateway.blocked_sends())
        ok = bool(results) and all(r.ok for r in results) and not stopped
        await asyncio.to_thread(skills.record_run, svc.conn, skill_id, ok,
                                {"auto": auto, "steps": [r.detail for r in results], "blocked": stopped})
        if stopped:
            await asyncio.to_thread(skills.forget, svc.conn, skill_id)
            return (f"What I learned on {host} ({what}) made the page try to send something. The agent's browser "
                    "stopped it, and I forgot that skill.")
        if not ok:
            failed = next((r.detail for r in results if not r.ok), "it didn't finish")
            return f"I tried what I learned on {host} ({what}), but a step didn't work ({failed})."
        return (f"I did what I learned on {host} without asking, as it worked twice before: {what}." if auto
                else f"I did what I learned on {host}: {what}.")

    def pausable(node):
        """A step the user can pause between two browser actions (Take control on the island). The next
        browser call raises PausedByUser; the step ends there and the paused step asks the user to hand
        back. Whatever the step had done is on the page, and fill_known reads the page again after."""
        async def run(state: ApplicationState) -> ApplicationState:
            token = IN_WORKFLOW.set(True)
            try:
                return await node(state)
            except PausedByUser:
                return persist(state, {"status": "paused", "events": _event(state, "paused", step=node.__name__)})
            finally:
                IN_WORKFLOW.reset(token)
        run.__name__ = node.__name__
        return run

    def unless_paused(route_fn):
        def route_(state: ApplicationState):
            return "paused" if state.get("status") == "paused" else route_fn(state)
        return route_

    async def paused(state: ApplicationState) -> ApplicationState:
        """The user has the agent's browser. Nothing happens there until they hand it back."""
        await gateway.release_barrier()  # nothing the agent armed may stop what the user does
        reply = interrupt({"kind": "needs_input", "task_id": state["task_id"], "paused": True, "questions": [],
                           "can_take_control": True, "notes": state.get("notes", [])}) or {}
        return {"status": "resumed", "handoff": reply.get("handoff"), "after_control": True, "notes": [],
                "events": _event(state, "handed_back")}

    def after_open(state: ApplicationState) -> Literal["fill_known", "duplicate", "__end__"]:
        if state.get("status") == "closed":
            return END
        return "duplicate" if state.get("status") == "duplicate" else "fill_known"

    async def _generate(state: ApplicationState, ref: str, question: str) -> tuple[FillAction | None, dict, str]:
        """Approved answer first, then RAG + Qwen + grounding check."""
        if svc.conn is not None and (approved := await asyncio.to_thread(find_approved_answer, svc.conn, question)):
            return (FillAction(ref, question, "textbox", approved["answer"], None, f"approved_answer:{approved['id']}"),
                    {"answer": approved["answer"], "evidence": approved["evidence"], "source": "approved"}, "")
        if svc.conn is not None and not general_question(question, state.get("company", ""))[1] and \
                (alike := await asyncio.to_thread(recall, svc.conn, svc.embedder, question, state.get("company", ""))) and alike.sure:
            return (FillAction(ref, question, "textbox", alike.answer, None, f"approved_answer:{alike.id}"),
                    {"answer": alike.answer, "evidence": [], "source": "approved"}, "")
        if svc.conn is None:
            return None, {}, "needs a written answer"
        if (kind := question_kind(question)) and (svc.llm is not None or ACHIEVEMENTS.search(question)):  # those are the resume's own lines, no model needed
            # Built from the resume's own lines: the model only picks which ones (resume_answers.py).
            job = svc.conn.execute("SELECT j.description, a.analysis FROM jobs j LEFT JOIN job_analysis a ON a.job_id = j.id "
                                   "WHERE j.id = %s", (state.get("job_id"),)).fetchone() if state.get("job_id") else None
            activity.say(f"Writing: {activity.short(question, 4)}", "think")
            if kind == "motivation":
                result = await asyncio.to_thread(motivation_answer, svc.llm, svc.conn, question,
                                                 title=state.get("title", ""), company=state.get("company", ""),
                                                 job=(job or {}).get("description") or "", embedder=svc.embedder,
                                                 skills=((job or {}).get("analysis") or {}).get("required_skills"))
            else:
                result = await asyncio.to_thread(experience_answer, svc.llm, svc.conn, question, svc.embedder)
            if result.status != "ok":
                return None, {"problems": result.problems}, "; ".join(result.problems)[:300]
            return (FillAction(ref, question, "textbox", result.answer, None, "generated"),
                    {"answer": result.answer, "evidence": result.evidence, "claims": result.claims,
                     "source": "generated"}, "")
        # Model, embedder and database calls block; keep them off the event loop so the MCP
        # session keeps answering pings while Qwen thinks.
        evidence, _ = await asyncio.to_thread(retrieve, svc.conn, question, embedder=svc.embedder, k=5)
        context = " at ".join(x for x in (state.get("title", ""), state.get("company", "")) if x)
        result = await asyncio.to_thread(generate_answer, svc.llm, question, evidence, job_context=context,
                                         style=svc.answer_style)
        if result.status != "ok":
            return None, {"problems": result.problems}, "; ".join(result.problems)[:300] or "not enough evidence"
        return (FillAction(ref, question, "textbox", result.answer, None, "generated"),
                {"answer": result.answer, "evidence": result.evidence, "claims": result.claims, "source": "generated"},
                "")

    async def _attach(ctrl: UploadControl, outgoing: Path, events: list[dict]) -> str:
        """Attach the resume and see that the page shows it: "yes", "unseen", "no", or "stuck". A page can offer its Attach button
        before its own script or uploader has loaded (Greenhouse: "Cannot read properties of undefined"), so what fails is tried
        again. "unseen": its hidden box holds the file, but the page never says so. When the line breaks during its upload,
        Greenhouse's page waits forever and has no button any more: stuck."""
        async def there() -> tuple[bool, list[UploadControl], str]:
            shown = await gateway.snapshot()
            now, words = resume_controls(upload_controls(shown, parse_console(await gateway.console()).inventory)), shown.text_content()
            # Many forms replace the box with the file's name once a file is attached. A visible box shows the name by itself.
            return outgoing.name.casefold() in words.casefold() or any(outgoing.name in c.chosen and not c.hidden for c in now), now, words

        clicked = False
        for attempt in range(ATTACH_TRIES):
            done, controls, words = await there()
            if done:
                return "yes"
            if attempt:
                if len(controls) != 1:
                    return "no" if controls or not clicked else "stuck"  # no longer clear which one: the user is asked
                ctrl = controls[0]
                if attempt > 2 and outgoing.name in ctrl.chosen:
                    return "unseen"  # three times is enough: the box has it, and this page doesn't tell
                events.append({"kind": "upload_again", "label": ctrl.label})
            # The page's button first. The box behind it is mostly invisible, and pressing that takes five seconds to fail.
            refs = ctrl.openers if ctrl.openers and attempt < ATTACH_TRIES - 1 else (*ctrl.openers, ctrl.ref)
            clicked = False
            for ref in refs:
                try:
                    await gateway.upload(ref, ctrl.label, outgoing)
                    clicked = True
                    break
                except ToolCallFailed as exc:  # an invisible input, or a button that opened no chooser
                    events.append({"kind": "upload_click_failed", "label": ctrl.label, "detail": str(exc)[:160]})
            looks = ATTACH_LOOKS if clicked else 0
            for look in range(1 + ATTACH_LOOKS_ON_THE_WAY):
                if look > looks:
                    break
                if look:
                    await gateway.settle(ATTACH_LOOK_EVERY)
                done, controls, now = await there()
                if done:
                    return "yes"
                new = "\n".join(x for x in now.splitlines() if x not in words)
                if _UPLOAD_FAILED.search(new):
                    break
                if clicked and (new or not controls):
                    looks = ATTACH_LOOKS_ON_THE_WAY  # it says something new, and no error: the file is on its way
            if attempt < ATTACH_TRIES - 1:
                await gateway.settle(ATTACH_PAUSE)
        return "no"

    def _was_sent(state: ApplicationState) -> bool:
        """Send was pressed for the form the user last approved."""
        return bool(state.get("review_nonce")) and gateway.ledger.attempted(state["task_id"], state["review_nonce"])

    async def fill_known(state: ApplicationState) -> ApplicationState:
        if state.get("after_control") and _was_sent(state):
            # The user took the browser after send (for the code the site mailed, or its check) and gave it back.
            return {**await _what_now(state), "after_control": False}
        try:
            snap = await gateway.snapshot_when_ready()
        except PageDidNotLoad:
            # Still the browser's error page after the user had control: ask again, in plain words.
            q = _did_not_load(after_next=False)
            mark = _round_mark([q], state.get("answers", {}))
            return persist(state, {"status": "page_not_loaded", "questions": [q], "round_mark": mark,
                                   "rounds": 0 if mark != state.get("round_mark") else state.get("rounds", 0) + 1,
                                   "events": _event(state, "page_not_loaded")})
        reopened = False
        if urlsplit(snap.url or "").scheme not in {"http", "https"}:
            # The browser lost the form: the app restarted while the user was answering or
            # reviewing. Open it again; the answers are stored by field key, not by ref, and
            # an approval for the old page no longer matches, so the user reviews again.
            reopen = state.get("page_url") or state["url"]
            check_apply_allowed(reopen)
            check_url(reopen, gateway.allowed_hosts)
            await gateway.navigate(reopen)
            snap = await gateway.snapshot_when_ready()
            reopened = True
        check_apply_allowed(snap.url or state["url"])  # also after a redirect to Indeed Apply
        if (check := GenericAdapter().detect_blocker(snap)) and check.kind == "challenge":
            # A check that tells people from programs is the user's to do. The agent never tries one.
            q = _human_check()
            mark = _round_mark([q], state.get("answers", {}))
            return persist(state, {"status": "human_check", "questions": [q], "round_mark": mark,
                                   "rounds": 0 if mark != state.get("round_mark") else state.get("rounds", 0) + 1,
                                   "events": _event(state, "human_check")})
        harness = parse_console(await gateway.console())
        inventory = harness.inventory
        usable, foreign = usable_fields(snap, gateway.allowed_hosts)
        usable = with_markers(usable, inventory)
        fields = {f.ref: f for f in usable}
        # Everything remembered about a field is stored under its stable key, which
        # includes the step (address and heading). Refs restart on every new page
        # (Playwright numbers e1, e2... per document), so a ref from step 1 can name a
        # different field on step 2; work in refs only within this round.
        step = f"{urlsplit(snap.url or state['url']).path}|{next(iter(snap.headings()), '')}"
        keys = field_keys(usable, step)
        answers = state.get("answers", {})
        job = _job(state)
        kept_from_user: dict[str, str] = {}
        if state.get("after_control"):
            planned = {a.ref: a.value for a in build_plan(list(fields.values()), profile, _hint_objects(
                {ref: state.get("hints", {})[k] for ref, k in keys.items() if k in state.get("hints", {})}), job).actions}
            kept_from_user = _users_changes(state, fields, keys, answers, planned)
        # A skill the user said yes to ("I learned this last time. Do it?") runs first, then the page is read again.
        skills_done = list(state.get("skills_done", []))
        notes = list(state.get("notes", []))
        for key, said in answers.items():
            if key.startswith("use_skill:") and f"{key}@{step}" not in skills_done:
                skills_done.append(f"{key}@{step}")
                if str(said).strip().lower() == "yes":
                    notes.append(await _use_skill(int(key.split(":", 1)[1]), host_of(snap), auto=False))
                    snap = await gateway.snapshot()
                    usable, foreign = usable_fields(snap, gateway.allowed_hosts)
                    usable = with_markers(usable, inventory)
                    fields = {f.ref: f for f in usable}
                    keys = field_keys(usable, step)
        answers = {**answers, **kept_from_user}
        declared = state.get("declared", {})
        groups = radio_groups(usable, step)
        stored_hints = dict(state.get("hints", {}))
        stored_generated = dict(state.get("generated", {}))
        stored_tried = set(state.get("tried_model", []))
        stored_hinted = set(state.get("hinted_by_model", []))
        hints_raw = {ref: stored_hints[k] for ref, k in keys.items() if k in stored_hints}
        hints_raw.update({r: (h.value if isinstance(h, FactKey) else h)
                          for r, h in hints_from_inventory(list(fields.values()), inventory).items()})
        tried = {ref for ref, k in keys.items() if k in stored_tried}
        hinted_by_model = [ref for ref, k in keys.items() if k in stored_hinted]
        events = list(state.get("events", []))

        plan = build_plan(list(fields.values()), profile, _hint_objects(hints_raw), job)
        unknown = [d for d in plan.decisions if d.classification.kind is FieldKind.UNKNOWN
                   and not d.field.disabled and d.field.ref not in tried and keys.get(d.field.ref) not in answers]
        if svc.llm is not None and svc.guess_fields and unknown:
            try:
                guesses = await asyncio.to_thread(classify_unknown_fields, svc.llm, [{"ref": d.field.ref, "role": d.field.role,
                                                             "label": d.field.label, "placeholder": d.field.placeholder or ""}
                                                            for d in unknown])
                for ref, g in guesses.items():
                    if g.meaning != "unknown":
                        hints_raw[ref] = g.meaning
                        hinted_by_model.append(ref)
            except AgentError as exc:
                events.append({"kind": "model_error", "task": "classify_fields", "error": str(exc)})
            tried |= {d.field.ref for d in unknown}

        # Answers typed by the user for this application.
        extra: list[FillAction] = []
        same_as = twins(list(fields.values()))
        refused: list[str] = []
        unreadable: dict[str, str] = {}  # ref -> why the user's answer can't go into this field as typed
        for ref, f in fields.items():
            if ref in groups:
                continue  # one question for the whole group, below
            if (said := declared.get(keys[ref])) and not f.disabled and classify(f).kind in _DECLARED_KINDS:
                box = f.role in {"checkbox", "switch"}
                if not box or f.checked is not True:
                    extra.append(FillAction(ref, f.label, "checkbox" if box else
                                            "combobox" if f.role in {"combobox", "listbox"} else "textbox",
                                            "true" if box else said, None, "user:declared"))
                continue
            value = answers.get(keys[ref])
            if value is None and ref in same_as and _is_empty(f):
                value = answers.get(keys.get(same_as[ref], ""))
            if value is None or f.disabled:
                continue
            if classify(f).kind in _USER_ONLY_KINDS or hints_raw.get(ref) == "user_only":
                refused.append(ref)  # entered by the user in the browser, never relayed through us
                continue
            field_type = _field_type(f.role)
            draft = stored_generated.get(keys[ref], {})
            source = ("generated:confirmed" if draft.get("source") == "generated" and draft.get("answer") == value
                      else "user:this_application")  # an edited draft is the user's own answer
            if f.role == "spinbutton":
                # A number box refuses "60 days": type the number the answer gives, or ask again in plain words.
                number = number_in(value)
                if number is None:
                    unreadable[ref] = f"this box only takes a number, and {value!r} isn't one number"
                    continue
                value = number
            if isinstance(key := classify(f).key, FactKey):
                value = with_scheme(key, value)  # "linkedin.com/in/name" goes in as an https address
            extra.append(FillAction(ref, f.label, field_type, value, None, source, otherwise=_otherwise(f.label)))
        for ref, group in groups.items():
            said = declared.get(group.key) or answers.get(group.key)
            if ref != group.ref or not said:
                continue
            if (m := group.member(said)) is None:
                unreadable[ref] = f"{said!r} isn't one of the choices"
            elif m.checked is not True:
                extra.append(FillAction(m.ref, m.label, "radio", "true", None,
                                        "user:declared" if group.key in declared else "user:this_application",
                                        question=group.label))

        # Open questions: approved or generated, grounded answers.
        generated = {ref: stored_generated[k] for ref, k in keys.items() if k in stored_generated}
        plan = build_plan(list(fields.values()), profile, _hint_objects(hints_raw), job)
        # What the user answered on an earlier form, found by its words or its meaning, goes in without asking. When the
        # true answer can differ by company it stands out on the review; when the question is only much alike, the user confirms it.
        listed = profile.fillable(FactKey.SKILLS)
        skills_known = list(listed.value) if listed and isinstance(listed.value, list) else []
        suggested: dict[str, tuple[str, str]] = {}
        remembered: set[str] = set()
        checks: dict[str, str] = {}
        dated = [i.model_dump(mode="json") for i in list_items(svc.conn, usable_only=True)] if svc.conn is not None else []
        said_total = profile.fillable(FactKey.TOTAL_EXPERIENCE_YEARS)
        total = float(said_total.value) if said_total and isinstance(said_total.value, (int, float)) else None

        async def _years(question: str, offered: list[str], role: str) -> tuple[str, str] | None:
            """"How many years of Java?" from the dates in the user's profile, and which entries say so."""
            worked = years_answer(dated, question, offered, total=total, whole=role == "spinbutton")
            return (worked[0], f"Worked out from your resume: {worked[1]}") if worked else None

        if svc.conn is not None:
            # "Company name, Title, Start date month ...": from the user's own entries, by the block each box stands in.
            history = job_and_school(usable, dated)
            remembered |= history.moot
            for f in usable:
                if (known := history.known.get(f.ref)) and keys.get(f.ref) not in answers and not f.disabled and (_is_empty(f) or f.checked is False):
                    remembered.add(f.ref)
                    extra.append(FillAction(f.ref, f.label, _field_type(f.role), known.value, None, known.because))
            for d in plan.decisions:
                group = groups.get(d.field.ref)
                ref, key = (group.ref, group.key) if group else (d.field.ref, keys.get(d.field.ref, ""))
                if ref in history.job_boxes and ref not in remembered:
                    continue  # nothing in the profile says it, and what was typed for a school is not it: ask
                asked_as = group.label if group else d.field.label
                if d.outcome not in {Outcome.NEEDS_USER, Outcome.USER_ONLY} or d.classification.kind in {FieldKind.CREDENTIAL, FieldKind.DECLARATION} or \
                        ref in remembered or ref in suggested or key in answers or key in declared or d.field.disabled or not may_keep(asked_as) or \
                        section_owner(d.field.section) != "applicant" or not _is_empty(d.field) or (group and group.answered):
                    continue
                found = await asyncio.to_thread(recall, svc.conn, svc.embedder, asked_as, job.company)
                if found is None:
                    if d.field.role in {"textbox", "spinbutton", "combobox", "listbox"} and (worked := await _years(asked_as, list(d.field.options), d.field.role)):
                        remembered.add(ref)
                        checks[key] = worked[1]
                        extra.append(FillAction(ref, d.field.label, _field_type(d.field.role), worked[0], None, FROM_DATES,
                                                choose=(lambda names, q=asked_as: next(iter(years_answer(dated, q, names, total=total) or ()), None))))
                    elif d.field.role in {"textbox", "combobox"} and (studied := education_answer(dated, asked_as)):
                        remembered.add(ref)
                        extra.append(FillAction(ref, d.field.label, _field_type(d.field.role), studied.value, None, studied.because,
                                                choose=studied.choose, otherwise=studied.otherwise))
                    elif d.field.role == "textbox" and (names := await asyncio.to_thread(named_skills, svc.conn, asked_as, skills_known, dated)):
                        remembered.add(ref)
                        checks[key] = "From the skills on your resume"
                        extra.append(FillAction(ref, d.field.label, "textbox", names, None, "picked: the skills on your resume"))
                    continue
                value, offered = found.answer, group.options if group else list(d.field.options)
                if offered and (value := equivalent_option(value, offered)) is None:
                    continue  # this form doesn't offer that answer: ask
                if not found.sure:
                    suggested[ref] = (value, _alike(found))
                    continue
                remembered.add(ref)
                if why := _why_recalled(found, asked_as, job.company):
                    checks[key] = why
                source = f"approved_answer:{found.id}"
                if group:
                    m = group.member(value)
                    extra.append(FillAction(m.ref, m.label, "radio", "true", None, source, question=group.label))
                else:
                    extra.append(FillAction(ref, d.field.label, _field_type(d.field.role), value, None, source,
                                            choose=lambda names, said=found.answer: equivalent_option(said, names), otherwise=_otherwise(asked_as)))
        # "If you answered no, please type N/A": what the form itself says to type.
        typed = {a.ref: a.shown[1] for a in [*plan.actions, *extra]}
        above: str | None = None
        for f in usable:
            group = groups.get(f.ref)
            if group is None and f.role == "textbox" and keys[f.ref] not in answers and _is_empty(f) and not f.disabled \
                    and f.ref not in typed and (says := follow_up_value(f.label, above)):
                extra.append(FillAction(f.ref, f.label, "textbox", says, None, "the form's own instructions"))
                remembered.add(f.ref)
            if group is not None:
                above = next((m.label for m in group.members if m.ref in typed or m.checked is True), None)
            elif f.role not in {"checkbox", "switch"}:
                above = typed.get(f.ref) or f.value or f.display
        gen_problems: dict[str, str] = {}
        gen_confirm: dict[str, dict[str, Any]] = {}  # drafts the user must confirm before anything is typed
        budget = MAX_GENERATED_PER_ROUND
        for d in plan.by_outcome(Outcome.NEEDS_GENERATION):
            ref = d.field.ref
            if keys.get(ref) in answers or not d.field.label:
                continue
            if ref in generated and generated[ref].get("answer"):
                if generated[ref].get("source") == "approved":  # approved by the user earlier
                    extra.append(FillAction(ref, d.field.label, "textbox", generated[ref]["answer"], None,
                                            generated[ref].get("source", "approved")))
                else:
                    gen_confirm[ref] = generated[ref]
                continue
            if ref in generated or budget == 0:
                gen_problems[ref] = "; ".join(generated.get(ref, {}).get("problems", [])) or "needs a written answer"
                continue
            if not d.field.required and not question_kind(d.field.label) and svc.conn is not None and \
                    not await asyncio.to_thread(has_approved_answer, svc.conn, d.field.label):
                # "How did you hear about us?": optional, and no resume says it. Asking the model costs
                # seconds (17 of 48 on the laptop) for an answer that can't pass the check. Left empty
                # and listed at review.
                generated[ref] = {"problems": ["optional, and not something your documents answer"]}
                gen_problems[ref] = generated[ref]["problems"][0]
                continue
            budget -= 1
            try:
                action, record, problem = await _generate(state, ref, d.field.label)
            except AgentError as exc:
                action, record, problem = None, {"problems": [str(exc)]}, str(exc)
            generated[ref] = record
            if action and record.get("source") == "approved":
                extra.append(action)
            elif action:
                # The grounding check is a filter, not a proof: a draft is shown with its
                # sources and typed only after the user confirms or edits it.
                gen_confirm[ref] = record
            else:
                gen_problems[ref] = problem

        # Resume upload, verified from the harness inventory.
        uploaded = state.get("uploaded_file")
        upload_problem = None
        controls = resume_controls(upload_controls(snap, inventory))
        if uploaded and (reopened or (controls and not any(c.chosen for c in controls)
                                      and uploaded not in snap.text_content())):
            # A reopened page (after a restart) or a re-rendered form has no file attached any
            # more, whatever the state says: attach it again rather than review a resume that isn't there.
            events.append({"kind": "upload_lost", "file": uploaded, "reopened": reopened})
            uploaded = None
        if state.get("resume_path") and not uploaded and controls:
            if len(controls) > 1:
                upload_problem = "several file upload fields; tell me which one takes the resume"
            else:
                ctrl = controls[0]
                outgoing = outgoing_copy(Path(state["resume_path"]), gateway.upload_root, state["task_id"],
                                         state.get("resume_filename") or state.get("resume_label"))
                went = await _attach(ctrl, outgoing, events)
                if went in {"yes", "unseen"}:
                    uploaded = outgoing.name
                    events.append({"kind": "uploaded", "file": uploaded, "label": ctrl.label, "seen": went == "yes"})
                    if went == "unseen":
                        notes.append("I attached your resume, but the page doesn't show its name. Look whether it is there before you send")
                elif went == "stuck" and state.get("reloads", 0) < RELOADS:
                    # Only loading the page again helps. The answers are kept by question, so nothing is asked again.
                    log.info("the resume's upload got stuck; the page is loaded again")
                    again = state.get("page_url") or snap.url or state["url"]
                    check_url(again, gateway.allowed_hosts)
                    await gateway.navigate(again)
                    fresh = {**state, "reloads": state.get("reloads", 0) + 1, "events": [*events, {"kind": "upload_stuck", "label": ctrl.label}]}
                    return {**await fill_known(fresh), "reloads": fresh["reloads"]}
                else:
                    upload_problem = "couldn't attach the resume here" if events[-1]["kind"] == "upload_click_failed" else \
                        "the page doesn't show the resume as attached"
            snap = await gateway.snapshot()

        wanted = {a.ref: a.value for a in [*plan.actions, *extra]}
        stood = state.get("settled", {})
        settled = frozenset(ref for ref, value in wanted.items() if ref in fields and not reopened
                            and stood.get(keys.get(ref, "")) == [value, fields[ref].value or fields[ref].display] and not _is_empty(fields[ref])
                            and fields[ref].role in {"combobox", "listbox"})
        report = await fill_known_fields(gateway, profile, extra_actions=extra, hints=_hint_objects(hints_raw),
                                         snapshot=snap, inventory=inventory, job=job, settled=settled)

        for a in report.filled:  # the list didn't have the user's own, so its "Other" was taken: said on the review
            if a.otherwise and a.ref in keys and plain(a.value).endswith(plain(a.otherwise)) and wanted.get(a.ref) != a.value:
                checks[keys[a.ref]] = f"{wanted.get(a.ref) or 'Yours'} isn't on this company's list, so I took {a.value}"
        answered = {ref for ref, k in keys.items() if k in answers or k in declared} | remembered
        to_agree: list[dict[str, Any]] = []
        questions: list[Question] = []
        asked_groups: set[str] = set()
        for d in report.plan.decisions:
            ref = d.field.ref
            if group := groups.get(ref):
                if group.key in asked_groups or group.key in answers or group.key in declared or group.answered or \
                        group.ref in remembered or d.outcome not in {Outcome.USER_ONLY, Outcome.NEEDS_USER, Outcome.NEEDS_APPROVAL}:
                    if group.answered and group.key not in asked_groups and d.classification.kind is FieldKind.DECLARATION:
                        asked_groups.add(group.key)
                        to_agree.append(_statement(group.ref, group.key, group.label, "radiogroup", next(m.label for m in group.members if m.checked is True), done=True))
                    continue
                if group.required or d.outcome is Outcome.NEEDS_APPROVAL:
                    asked_groups.add(group.key)
                    q = Question(ref=group.ref, key=group.key, label=group.label, role="radiogroup", options=group.options,
                                 outcome=d.outcome.value, reason=d.classification.reason or d.reason,
                                 proposed=d.field.label if d.outcome is Outcome.NEEDS_APPROVAL else None)
                    if d.outcome is Outcome.USER_ONLY:
                        q["kind"] = _DECLARED_KINDS.get(d.classification.kind, "credential")
                    if group.ref in suggested:
                        q.update(proposed=suggested[group.ref][0], reason=suggested[group.ref][1])
                    if d.classification.key and (known := profile.fillable(d.classification.key)):
                        q["saved"] = str(known.value)
                    questions.append(q)
                continue
            if ref in answered and ref not in refused:
                continue
            if ref in gen_confirm:
                draft = gen_confirm[ref]
                questions.append(Question(ref=ref, key=keys.get(ref, ""), label=d.field.label, role=d.field.role,
                                          options=[], outcome="confirm_generated", proposed=draft["answer"],
                                          claims=draft.get("claims", []),
                                          reason="a draft from your documents; check each sentence against its "
                                                 "source, edit it if needed and send it back to have it typed in"))
                continue
            if d.outcome is Outcome.NEEDS_GENERATION and ref not in gen_problems:
                continue  # answered by an approved answer this round
            done_on_page = (d.field.checked is True if d.field.role in {"checkbox", "switch", "radio"}
                            else not _is_empty(d.field))  # a dropdown still on "Choose" is not answered
            if d.outcome in {Outcome.USER_ONLY, Outcome.NEEDS_USER, Outcome.NEEDS_GENERATION} and done_on_page:
                if d.classification.kind is FieldKind.DECLARATION:  # also one the page ticked by itself: sending agrees to it
                    to_agree.append(_statement(ref, keys.get(ref, ""), d.field.label, d.field.role,
                                               "true" if d.field.role in {"checkbox", "switch"} else d.field.value or d.field.display or "", done=True))
                continue  # already answered on the page (by the user in the browser); shown at review
            waiting = d.outcome in {Outcome.NEEDS_USER, Outcome.USER_ONLY, Outcome.NEEDS_APPROVAL,
                                    Outcome.NEEDS_GENERATION}
            if waiting and ref in same_as and not d.field.options and same_as[ref] in {q["ref"] for q in questions}:
                continue  # the same thing asked twice: the answer to the first goes into both
            if waiting and (d.field.required or d.outcome is Outcome.NEEDS_APPROVAL):
                reason = gen_problems.get(ref, d.reason)
                if d.outcome is Outcome.USER_ONLY:
                    reason = {FieldKind.DECLARATION: "The form asks you to agree to this. I do it only when you say so",
                              FieldKind.PROTECTED_ATTRIBUTE: "A personal question. I never work this one out"}.get(d.classification.kind, reason)
                kind = _DECLARED_KINDS.get(d.classification.kind, "credential") if d.outcome is Outcome.USER_ONLY else None
                if kind == "credential":
                    reason = f"{reason}. Only you can answer this: do it in {AGENT_WINDOW}, then press Continue"
                q = Question(ref=ref, key=keys.get(ref, ""), label=d.field.label, role=d.field.role,
                             options=real_options(d.field.options), outcome=d.outcome.value,
                             reason=suggested[ref][1] if ref in suggested else reason,
                             proposed=d.action.value if d.action else suggested.get(ref, (None,))[0])
                if kind:
                    q["kind"] = kind
                if d.action is None and d.classification.key and (known := profile.fillable(d.classification.key)):
                    q["saved"] = str(known.value)  # it is saved, but this form's choices don't have it
                questions.append(q)
        for ref, why in unreadable.items():
            f = fields[ref]
            questions.append(Question(ref=ref, key=keys.get(ref, ""), label=f.label, role=f.role, options=[],
                                      outcome="needs_user", reason=why, proposed=None, tell=True))
        kinds = {d.field.ref: d.classification.key for d in plan.decisions}
        for m in report.mismatches:
            group = groups.get(m.action.ref)
            known = profile.fillable(key) if (key := kinds.get(m.action.ref)) else None
            offered = group.options if group else list(m.options)
            questions.append(Question(ref=group.ref if group else m.action.ref,
                                      key=group.key if group else keys.get(m.action.ref, ""), label=m.action.shown[0],
                                      role="radiogroup" if group else m.action.field_type, options=offered,
                                      outcome="verification_failed", reason=m.reason,
                                      proposed=m.action.shown[1] if not offered or m.action.shown[1] in offered else None,
                                      saved=str(known.value) if known else m.action.shown[1] if m.action.key is not None else None))
        if upload_problem:
            questions.append(Question(ref=controls[0].ref if controls else "", label="Resume", role="button", options=[],
                                      outcome="upload", reason=upload_problem, proposed=state.get("resume_label")))
        elif controls and not uploaded and not state.get("resume_path") and not any(c.chosen for c in controls):
            questions.append(Question(ref=controls[0].ref, label=controls[0].label, role="button", options=[],
                                      outcome="upload", reason="no resume selected for this application", proposed=None))

        # "If you answered no, type N/A" waits for the answer above it when that is being asked now.
        order = {ref: i for i, ref in enumerate(fields)}
        asked_at = {order[q["ref"]] for q in questions if q["ref"] in order}
        questions = [q for q in questions if not (is_follow_up(q["label"]) and q["ref"] in order
                                                  and order[q["ref"]] - 1 in asked_at)]

        # A dropdown built from a text box shows its choices only while it is open. Read them once, so the
        # user picks from the list instead of guessing what it says.
        choices = dict(state.get("choices", {}))
        choices.update({keys[m.action.ref]: list(m.options) for m in report.mismatches
                        if m.action.ref in keys and m.action.ref not in groups and m.action.field_type == "combobox"})
        looked = False
        for q in questions:
            f = fields.get(q["ref"])
            if f is None or f.role != "combobox" or q["options"] or q.get("kind") == "credential" or \
                    q["outcome"] not in {"needs_user", "user_only", "needs_approval", "verification_failed"}:
                continue
            if q["key"] not in choices:
                activity.say(f"Reading choices: {activity.short(q['label'], 3)}")
                choices[q["key"]] = await read_options(gateway, q["ref"], q["label"])
                looked = True
            q["options"] = choices[q["key"]]
            if q["options"] and q.get("proposed") and q["proposed"] not in q["options"]:
                q["proposed"] = equivalent_option(q["proposed"], q["options"])
        choices.update({keys[ref]: list(names) for ref, names in report.choices.items() if ref in keys})

        # Now that every list was read: what the form only wants agreed to waits for the review, and what an earlier answer
        # or the resume settles is chosen here. Only the rest is asked.
        name = profile.fillable(FactKey.FULL_NAME)
        picked: dict[str, tuple[list[str], str, str]] = {}  # ref -> (choices, source, why to look at it)
        waits: dict[str, Question] = {}  # what waits for the review, as the question it would be on a step without a send button
        left: list[Question] = []
        for q in questions:
            offered = real_options(q.get("options") or [])
            probe = FormField(q["ref"], "combobox" if q["role"] == "radiogroup" else q["role"], q["label"], None, None, None, False, True, False, options=tuple(offered))
            if q.get("kind") == "declaration" and q["ref"] in fields:
                value = agreement(probe) or (signature(q["label"], str(name.value) if name else None, date.today().strftime("%d %b %Y"))
                                             if probe.role == "textbox" else None)
                if value is not None and q["key"] not in state.get("by_hand", []):
                    to_agree.append(_statement(q["ref"], q["key"], q["label"], q["role"], value))
                    waits[q["ref"]] = q
                    continue
            elif offered and q["ref"] in fields and q["outcome"] in {"needs_user", "user_only", "verification_failed"} and q.get("kind") != "credential" \
                    and svc.conn is not None and not q.get("proposed"):
                # The list says more than the question does: "What do you identify as?" with Male and Female is about gender.
                key_now = classify(probe, company=job.company).key if not q.get("saved") else None
                if key_now and (fact := profile.fillable(key_now)) and (one := match_option(fact, tuple(offered), profile)[0]):
                    picked[q["ref"]] = ([one], fact.source, "Your saved answer" if key_now in PERSONAL_KEYS or key_now in SENSITIVE_KEYS else "")
                    continue
                found = await asyncio.to_thread(recall, svc.conn, svc.embedder, q["label"], job.company) if may_keep(q["label"]) else None
                if found and (one := equivalent_option(found.answer, offered)):
                    if found.sure:
                        picked[q["ref"]] = ([one], f"approved_answer:{found.id}", _why_recalled(found, q["label"], job.company))
                        continue
                    q.update(proposed=one, reason=_alike(found))
                elif not q.get("kind") and (worked := await _years(q["label"], offered, "combobox")):
                    picked[q["ref"]] = ([worked[0]], FROM_DATES, worked[1])
                    continue
                elif not q.get("kind"):
                    chosen = await asyncio.to_thread(pick_choice, svc.conn, svc.llm, svc.embedder, q["label"], offered, skills=skills_known,
                                                     several=bool(_SEVERAL.search(q["label"])), items=dated)
                    if chosen:
                        picked[q["ref"]] = (chosen.values, f"{'picked by the model' if chosen.by_model else 'picked'}: {chosen.because}", f"I picked this from your resume: {chosen.because}")
                        continue
            left.append(q)
        if picked:
            asked_again = {q["ref"]: q for q in questions if q["ref"] in picked}
            more = await fill_these(gateway, [
                FillAction((groups[ref].member(v).ref if ref in groups else ref), v if ref in groups else asked_again[ref]["label"],
                           "radio" if ref in groups else _field_type(asked_again[ref]["role"]), "true" if ref in groups else v, None, source,
                           question=groups[ref].label if ref in groups else "")
                for ref, (values, source, _) in picked.items() for v in values], list(fields.values()), profile)
            failed = {groups[m.action.ref].ref if m.action.ref in groups else m.action.ref for m in more.mismatches}
            for ref, (values, source, why) in picked.items():
                if ref in failed:
                    left.append(asked_again[ref])
                    continue
                q = asked_again[ref]
                report.filled.append(FillAction(ref, q["label"], "combobox", ", ".join(values), None, source))
                report.mismatches = [m for m in report.mismatches if (groups[m.action.ref].ref if m.action.ref in groups else m.action.ref) != ref]
                if why:
                    checks[q["key"]] = why
            report.snapshot, looked = more.snapshot or report.snapshot, False
        questions = left

        # Mirage only when unlabelled fields are still unknown.
        visual = state.get("visual")
        unlabeled_unknown = [q for q in questions if not q["label"]]
        if svc.vision is not None and svc.screenshot_dir is not None and unlabeled_unknown and not visual:
            path = svc.screenshot_dir / f"{state['task_id']}-{state.get('fill_round', 0)}.png"
            await gateway.screenshot(str(path))
            v = await asyncio.to_thread(svc.vision.observe, path, report.snapshot or snap)
            visual = {"agreement": v.agreement, "only_visual": v.only_visual, "seconds": round(v.seconds, 2),
                      "error": v.error}

        final = await gateway.snapshot() if looked else report.snapshot or snap
        relevant = {a.ref for a in report.filled} | {f.ref for f in final.form_fields()
                                                     if f.required or not _is_empty(f) or f.checked is True}
        submit = _choose_submit(final, harness, relevant)
        nxt = None if submit else _choose_next(final)
        if submit is None and waits:  # the site wants these before its next step, so they can't wait for the review
            questions += waits.values()
            to_agree = [a for a in to_agree if a["ref"] not in waits]
        signature_now = step_signature(final)
        next_step_key = None  # [host, step] of the Next control seen on this round, asked about or pressed
        if nxt is not None and not questions:
            label = _text_of(nxt)
            control = f"control|{signature_now}|{normalize_label(label)}"
            host, step = step_of(final.url or state["url"], next(iter(final.headings()), ""), label)
            next_step_key = [host, step]
            said = answers.get(control)
            if submit is None and said == "submit":
                submit, nxt = nxt, None  # the user said this control is the final submit: review it like one
            else:
                # Ask the first time this button appears on this step of this site; remember a yes.
                approved = said == "next" or (svc.conn is not None and
                                              await asyncio.to_thread(steps.is_approved, svc.conn, host, step))
                blocked = state.get("next_blocked", {}).get(signature_now)
                why = (blocked if blocked else
                       "pressing it before didn't move to a new step" if signature_now in state.get("visited_steps", [])
                       else harness_blocks(nxt, final, harness)
                       or (None if approved else f"this is the first time I've seen it on {host}"))
                if why:
                    if blocked:
                        why += (". If you're sure it only saves this step, press it yourself in "
                                f"{AGENT_WINDOW}, and tell me when you're done")
                    questions.append(Question(
                        ref=nxt.ref or "", key=control, label=label, role="button", options=["next", "submit"],
                        outcome="confirm_next", proposed=None,
                        reason=f"I won't press {label!r} without you: {why}. Answer 'next' if it only moves to the "
                               f"next step (I'll remember that for this step of {host}), or 'submit' if it sends the "
                               "application, and I'll show you the review first."))
                    nxt = None
        if submit is None and nxt is None and not questions:
            # Never ask the user to approve a submission that can't happen.
            questions.append(Question(ref="", key="", label="Submit button", role="button", options=[],
                                      outcome="no_submit", proposed=None,
                                      reason="I can't find this form's submit button or a Next button; finish this "
                                             "step in the browser, then hand back"))
        if questions and svc.conn is not None:
            # The same obstacle as last time on this site: a kept skill can get past it. A trusted one
            # (two good runs) runs without asking; otherwise the user is asked first.
            host = host_of(snap)
            labels = [q["label"] for q in questions if q.get("label")]
            for skill in await asyncio.to_thread(skills.find_for, svc.conn, host, step, labels):
                mark = f"offered:{skill['id']}@{step}"
                if mark in skills_done or f"use_skill:{skill['id']}@{step}" in skills_done:
                    continue  # offered or used on this step already: never twice
                draft = ProcedureDraft.model_validate(skill["procedure"])
                dry = await run_procedure(gateway, draft, profile, dry_run=True)
                if not dry or not all(r.ok for r in dry):
                    continue  # its buttons aren't on this page
                skills_done.append(mark)
                if skill["status"] == "trusted":
                    notes.append(await _use_skill(skill["id"], host, auto=True))
                    return persist(state, {"status": "skill_ran", "skills_done": skills_done, "notes": notes,
                                           "current_step": step,
                                           "events": _event(state, "skill_used", skill=skill["name"], auto=True)})
                questions.insert(0, Question(
                    ref="", key=f"use_skill:{skill['id']}", label="I learned this last time. Do it?", role="",
                    options=["yes", "no"], outcome="use_skill", proposed=None,
                    reason=f"On {host} you did this: " + "; ".join(skills.describe(draft)) + "."))
                break
        # Whatever went wrong before: a box the form needs is never left empty in silence. The review only opens
        # when each one is filled, or asked about.
        agreeing = {a["ref"] for a in to_agree}
        done = {a.ref for a in report.filled} | {q["ref"] for q in questions} | agreeing
        groups_now = {g.key: g for g in radio_groups(final.form_fields(), step).values()}
        for f in final.form_fields():
            if f.required and f.role not in {"radio", "checkbox", "switch"} and _is_empty(f) and not f.disabled and f.landmark is None \
                    and f.frame_url is None and f.ref not in done and f.label and same_as.get(f.ref) not in done:
                questions.append(Question(ref=f.ref, key=keys.get(f.ref, ""), label=f.label, role=f.role, options=real_options(f.options),
                                          outcome="needs_user", reason="the form needs this and it is still empty", proposed=None, tell=True))
        for g in groups_now.values():
            if g.required and not g.answered and not any(m.ref in done for m in g.members):
                questions.append(Question(ref=g.ref, key=g.key, label=g.label, role="radiogroup", options=g.options, outcome="needs_user",
                                          reason="the form needs this and it is still empty", proposed=None, tell=True))
        if questions:
            await gateway.release_barrier()  # the user may need to act in the agent's browser
        filled_now = {a.ref for a in report.filled}
        asked = {q["ref"] for q in questions} | agreeing
        empty = [{"label": f.label, "role": f.role, "required": f.required, "section": f.section,
                  "reason": "left empty"}
                 for f in final.form_fields() if f.frame_url is None and f.ref not in filled_now and f.ref not in asked
                 and not f.disabled and _is_empty(f)]
        # An optional question with choices that nobody answered: said once, for the whole question.
        empty += [{"label": g.label, "role": "radiogroup", "required": g.required, "section": g.members[0].section, "reason": "left empty"}
                  for g in groups_now.values() if not g.answered and not any(m.ref in filled_now or m.ref in asked for m in g.members)]
        empty += [{"label": f.label, "role": f.role, "required": f.required, "section": f.section,
                   "reason": (f"inside a frame from {urlsplit(f.frame_url or '').hostname or 'an unknown site'}, "
                              "which you haven't approved; not filled") if f.frame_url is not None else
                             "in the page's header, footer, navigation or sidebar, outside the application; not filled"}
                  for f in foreign]
        if controls and not uploaded and not any(q["outcome"] == "upload" for q in questions):
            empty.append({"label": controls[0].label, "role": "button", "required": False, "section": None,
                          "reason": "no file attached"})
        # What the agent typed in an earlier round is still the agent's, not something "already on
        # the page": only a value that differs from what was typed there counts as someone else's.
        typed_before = {f.get("key"): f.get("value") for f in state.get("filled", [])}
        on_page = [{"label": f.label, "role": f.role, "value": f.value or f.display, "section": f.section}
                   for f in final.form_fields() if f.frame_url is None and f.ref not in filled_now
                   and f.role not in {"checkbox", "radio", "switch"} and not _is_empty(f)
                   and not (keys.get(f.ref) in typed_before
                            and _values_same(typed_before[keys.get(f.ref)], f.value or f.display))]
        # Only a round that changes nothing counts toward giving up: a field filled with a new value, a new set of
        # questions, new answers from the user or a reopened page is progress (s5).
        mark = _round_mark(questions, {**state.get("answers", {}), **declared})
        before = {(f.get("key"), str(f.get("value"))) for f in state.get("filled", [])}
        filled_key = lambda ref: groups[ref].key if ref in groups else keys.get(ref, ref)  # noqa: E731
        newly = {(filled_key(a.ref), str(a.shown[1])) for a in report.filled} - before
        moved = bool(newly) or reopened or mark != state.get("round_mark")
        now_on_page = {f.ref: f for f in final.form_fields()}

        def _offers(ref: str) -> dict[str, Any]:
            """The role and choices of a filled box, so that its value can be changed on the review."""
            if ref in groups:
                return {"role": "radiogroup", "options": groups[ref].options}
            f = now_on_page.get(ref) or fields.get(ref)
            return {"role": f.role if f else "textbox", "options": (real_options(f.options) if f else []) or choices.get(keys.get(ref, ""), [])}

        update: ApplicationState = {
            "status": "waiting_user" if questions else "filled",
            "rounds": 0 if moved else state.get("rounds", 0) + 1,
            "after_control": False,
            "answers": answers,
            "current_step": step,
            "skills_done": skills_done,
            "notes": notes,
            "round_mark": mark,
            "fill_round": state.get("fill_round", 0) + 1,
            "questions": questions,
            "hints": {**stored_hints, **{keys[r]: v for r, v in hints_raw.items() if r in keys}},
            "hinted_by_model": sorted(stored_hinted | {keys[r] for r in hinted_by_model if r in keys}),
            "tried_model": sorted(stored_tried | {keys[r] for r in tried if r in keys}),
            "generated": {**stored_generated, **{keys[r]: g for r, g in generated.items() if r in keys}},
            "uploaded_file": uploaded,
            "visual": visual,
            # Keyed by field key, so a later step whose refs repeat (e2, e3...) can't overwrite step 1's values.
            "filled": list({**{f.get("key", f["ref"]): f for f in state.get("filled", [])},
                            **{filled_key(a.ref): {"ref": groups[a.ref].ref if a.ref in groups else a.ref, "key": filled_key(a.ref), "label": a.shown[0],
                                                   "value": a.shown[1], "source": a.source, **_offers(a.ref)}
                               for a in report.filled}}.values()),
            "to_agree": [a for a in state.get("to_agree", []) if a.get("step") != step] + [{**a, "step": step} for a in to_agree],
            "checks": {**{k: v for k, v in state.get("checks", {}).items() if k not in answers}, **{k: v for k, v in checks.items() if k not in answers}},
            "settled": {**stood, **{keys[a.ref]: [wanted[a.ref], now_on_page[a.ref].value or now_on_page[a.ref].display]
                                    for a in report.filled if a.ref in keys and a.ref in wanted and a.ref in now_on_page}},
            "choices": choices,
            "mismatches": [{"ref": m.action.ref, "observed": m.observed, "reason": m.reason} for m in report.mismatches],
            "submit_ref": submit.ref if submit else None,
            "submit_label": _text_of(submit) if submit else None,
            "next_ref": nxt.ref if nxt else None,
            "next_step_key": next_step_key,
            "step_signature": signature_now,
            "next_label": _text_of(nxt) if nxt else None,
            # Earlier steps' lists stay: the review must show what was left empty on every step.
            "empty": [e for e in state.get("empty", []) if e.get("step") != step] + [{**e, "step": step} for e in empty],
            "on_page": [e for e in state.get("on_page", []) if e.get("step") != step]
                       + [{**e, "step": step} for e in on_page],
            "page_url": final.url,
            "page_heading": next(iter(final.headings()), None),
            "review_digest": review_digest(final, submit.ref if submit else None,
                                           attached_files(await gateway.console())),
            "events": events + ([{"kind": "kept_your_changes", "fields": len(kept_from_user)}] if kept_from_user else [])
                      + [{"kind": "filled", "filled": len(report.filled), "questions": len(questions),
                                 "refused": refused, "browser_calls": report.browser_calls,
                                 "llm_calls": len(svc.llm.calls) if svc.llm else 0,
                                 "seconds": round(report.seconds, 3)}],
        }
        return persist(state, update)

    def route(state: ApplicationState) -> Literal["ask_user", "prepare_review", "next_step", "stuck", "fill_known", "after_check", "__end__"]:
        if state.get("status") == "skill_ran":
            return "fill_known"  # read the page the skill left
        if state.get("status") in AFTER_SEND and _was_sent(state):
            return "after_check"
        if state.get("status") in OVER_AFTER_SEND:
            return END
        skill = state.get("learned_skill")
        if state.get("questions") or (skill and not skill.get("decided")):
            return "stuck" if state.get("rounds", 0) >= MAX_FILL_ROUNDS else "ask_user"
        if state.get("submit_ref"):
            return "prepare_review"  # the final step: review only here
        if state.get("next_ref") and state.get("steps", 0) < MAX_STEPS:
            return "next_step"
        return "stuck"

    async def next_step(state: ApplicationState) -> ApplicationState:
        """Press a Next control the harness reported as unable to submit, then check what happened.

        Stops (and reports a possible submission) if the page shows a
        confirmation or the harness saw a form submit event. Records the step,
        so the same step is never pressed twice.
        """
        events0 = parse_console(await gateway.console())
        visited = [*state.get("visited_steps", []), state.get("step_signature") or ""]
        host, step = state.get("next_step_key") or [None, None]
        # Once Next is pressed, the agent reads what it did before the user can take over: a pause asked
        # for meanwhile takes effect at the next step's first browser call.
        async with gateway.no_pause():
            try:
                await gateway.press_next(state["next_ref"], state.get("next_label") or "Next")
            except ApprovalRequired as exc:  # the barrier didn't start: ask instead of pressing
                reason = "the browser helper didn't confirm it could stop a send, so I didn't press it"
                return persist(state, {"status": "next_refused",
                                       "next_blocked": {**state.get("next_blocked", {}), state.get("step_signature") or "": reason},
                                       "events": _event(state, "next_refused", reason=str(exc))})
            await gateway.settle()  # a transition or a timer can send a moment after the click
            try:
                after = await gateway.snapshot()
            except PageDidNotLoad:
                # The browser shows its own error page. Nothing more is pressed: the user takes over,
                # and on Continue the agent reads whatever page they leave it on.
                return persist(state, {"status": "page_not_loaded", "visited_steps": visited,
                                       "questions": [_did_not_load(after_next=True)],
                                       "events": _event(state, "page_not_loaded", button=state.get("next_label"))})
            events1 = parse_console(await gateway.console())
        submitted = any(a.get("type") == "submit" for a in newer(events0.actions, events1.actions))
        stopped = newer(events0.blocked, events1.blocked)
        if stopped:
            # The page tried to send when Next was pressed; the barrier stopped it. Forget the
            # approval for this step and ask the user, saying what was stopped.
            if svc.conn is not None and host and step:
                await asyncio.to_thread(steps.forget, svc.conn, host, step)
            how = ", ".join(dict.fromkeys(b["how"] for b in stopped))
            return persist(state, {"status": "send_blocked", "visited_steps": visited,
                                   "next_blocked": {**state.get("next_blocked", {}), state.get("step_signature") or "":
                                                    f"when I pressed it, the page tried to send ({how}) and the "
                                                    "agent's browser stopped it"},
                                   "events": _event(state, "send_blocked", button=state.get("next_label"), how=how)})
        if submitted or _CONFIRMATION.search(after.text_content()):
            return persist(state, {"status": "submitted_unconfirmed", "visited_steps": visited,
                                   "events": _event(state, "unexpected_submission", button=state.get("next_label"),
                                                    reason="the page submitted when a Next-type button was pressed; "
                                                           "check the employer's site before doing anything else")})
        return persist(state, {"status": "step_advanced", "steps": state.get("steps", 0) + 1, "rounds": 0,
                               "visited_steps": visited,
                               "events": _event(state, "next_step", step=state.get("steps", 0) + 1,
                                                button=state.get("next_label"))})

    def after_next(state: ApplicationState) -> Literal["fill_known", "ask_user", "__end__"]:
        if state.get("status") == "page_not_loaded":
            return "ask_user"
        return END if state.get("status") == "submitted_unconfirmed" else "fill_known"

    def ask_user(state: ApplicationState) -> ApplicationState:
        # Nothing but the interrupt: this node re-runs on resume.
        reply = interrupt({
            "kind": "needs_input", "task_id": state["task_id"], "questions": state.get("questions", []),
            "can_take_control": True, "learned_skill": state.get("learned_skill"), "visual": state.get("visual"),
            "notes": state.get("notes", []), "again": state.get("rounds", 0) > 0,
        }) or {}
        skill = state.get("learned_skill")
        if skill and not skill.get("decided"):
            skill = {**skill, "decided": True, "confirm": bool(reply.get("confirm_skill"))}
        # Clients answer by ref (the ref they were shown); store by the field's stable key.
        by_ref = {q["ref"]: q.get("key") for q in state.get("questions", []) if q.get("ref")}
        given = {by_ref.get(k) or k: v for k, v in (reply.get("answers") or {}).items() if v is not None}
        approved_next = [q for q in state.get("questions", []) if q.get("outcome") == "confirm_next"
                         and str(given.get(q.get("key") or "", "")).strip().lower() == "next"]
        # The user's own press or choice in the panel for a consent, declaration or personal question.
        may = {q.get("key"): q for q in state.get("questions", []) if q.get("kind") in {"declaration", "personal"}}
        said = {by_ref.get(k) or k: str(v) for k, v in (reply.get("declared") or {}).items() if v}
        declared = {k: v for k, v in said.items() if k in may and
                    (v == "true" if may[k]["role"] in {"checkbox", "switch"} else bool(v.strip()))}
        return {"answers": {**state.get("answers", {}), **given}, "approved_next": approved_next,
                "declared": {**state.get("declared", {}), **declared},
                # Giving up is for a run going round by itself. A person who pressed Continue is still there.
                "rounds": 0 if reply.get("by_user") else state.get("rounds", 0),
                "handoff": reply.get("handoff"), "learned_skill": skill, "notes": [],
                "after_control": bool(reply.get("after_control"))}

    async def learn(state: ApplicationState) -> ApplicationState:
        """Turn what the user did while they had control into steps to keep or forget; act on Keep or Forget."""
        events = list(state.get("events", []))
        if svc.conn is not None and state.get("approved_next") and state.get("next_step_key"):
            host, step = state["next_step_key"]
            await asyncio.to_thread(steps.approve, svc.conn, host, step)  # asked once per site and step
            events.append({"kind": "next_approved", "host": host})
        skill = state.get("learned_skill")
        notes = list(state.get("notes", []))
        if skill and skill.get("decided") and svc.conn is not None:
            # Keep or Forget, from the island. A kept skill is offered again only for the same obstacle on
            # the same site; it is checked again before every use (its buttons must be on the page).
            if skill.get("confirm"):
                try:
                    status = await asyncio.to_thread(skills.keep, svc.conn, skill["id"], skill.get("obstacle") or {})
                    events.append({"kind": "skill_kept", "skill": skill["name"], "status": status})
                except AgentError as exc:
                    notes.append(f"I couldn't keep those steps: {exc}")
                    events.append({"kind": "skill_refused", "skill": skill["name"], "reason": str(exc)})
            else:
                await asyncio.to_thread(skills.forget, svc.conn, skill["id"])
                events.append({"kind": "skill_forgotten", "skill": skill["name"]})
            skill = None
        handoff = state.get("handoff")
        if handoff and svc.llm is not None and svc.conn is not None and not _was_sent(state):  # a code or a site's check is nothing to learn
            # What the user did while they had control. Typed text, passwords and codes were never recorded
            # (the harness keeps only that a box was typed in); a submit is never part of a skill.
            actions = actions_between(parse_console(await gateway.console()), int(handoff.get("started_ms", 0)),
                                      int(handoff.get("ended_ms", 2**53)))
            actions = [a for a in actions if a.get("type") in {"click", "check", "uncheck", "select", "fill"}]
            if actions:
                host = urlsplit(state.get("page_url") or state["url"]).hostname or ""
                try:
                    draft = await asyncio.to_thread(extract_procedure, svc.llm, host,
                                                    str(handoff.get("goal", "complete the form"))[:300], actions)
                    if skills.useful(draft):
                        sid, version = save_draft(svc.conn, host, draft)
                        labels = handoff.get("labels") or [q.get("label", "") for q in state.get("questions", [])]
                        skill = {"id": sid, "version": version, "name": draft.name, "purpose": draft.purpose,
                                 "procedure": draft.model_dump(), "plain": skills.describe(draft), "host": host,
                                 "obstacle": {"step": state.get("current_step") or "", "labels": [x for x in labels if x]},
                                 "decided": False}
                        events.append({"kind": "skill_drafted", "skill": draft.name, "actions": len(actions)})
                    else:  # nothing worth keeping, or a step a skill may never take: don't ask
                        events.append({"kind": "skill_not_kept", "reasons": skills.unsafe_steps(draft)})
                except AgentError as exc:
                    events.append({"kind": "model_error", "task": "extract_procedure", "error": str(exc)})
            else:
                events.append({"kind": "handoff_no_actions"})
        return persist(state, {"learned_skill": skill, "handoff": None, "notes": notes, "events": events})

    async def prepare_review(state: ApplicationState) -> ApplicationState:
        # The review's resume line says what the page shows attached, not what the state remembers.
        console = await gateway.console()
        attached = attached_files(console) if console.strip() else None  # None: no helper, nothing to read
        if (uploaded := state.get("uploaded_file")) and attached is not None and uploaded not in attached and \
                uploaded in (await gateway.snapshot()).text_content():
            attached = [*attached, uploaded]  # the page replaced the file box with the file's name
        own = {"own_boxes": await gateway.copy_form()} if svc.own is not None and svc.own.takes(state.get("page_url") or state["url"]) else {}
        return persist(state, {**own, "review_nonce": uuid.uuid4().hex, "status": "awaiting_approval",
                               "attached_now": attached, "events": _event(state, "ready_for_review")})

    def before_review(state: ApplicationState) -> Literal["review", "hand_over"]:
        """The user checks a form where it is sent: on the island, or in their own Chrome when the site only takes it there."""
        return "hand_over" if svc.own is not None and svc.own.takes(state.get("page_url") or state["url"]) and state.get("own_boxes") and not state.get("from_here") else "review"

    def hand_over(state: ApplicationState) -> ApplicationState:
        """Give the finished form to the user's own Chrome. Nothing is sent here: the user presses Submit there."""
        assert svc.own is not None
        name = state.get("uploaded_file")
        stored = next(iter((gateway.upload_root / "outgoing" / re.sub(r"[^A-Za-z0-9_-]", "", state["task_id"])[:64]).glob("*")), None) if name else None
        svc.own.offer({
            "url": state.get("page_url") or state["url"], "id": state["task_id"], "company": state.get("company", ""), "title": state.get("title", ""),
            "boxes": state.get("own_boxes", []), "resume_path": str(stored) if stored else None,
            "look": [{"l": f["label"], "why": why} for f in state.get("filled", []) if (why := _why_check(state, f))],
            "yours": [a["label"] for a in state.get("to_agree", []) if not a["done"]]})
        return persist(state, {"status": IN_YOUR_CHROME, "events": _event(state, IN_YOUR_CHROME, boxes=len(state.get("own_boxes", [])), resume=bool(stored))})

    def in_your_chrome(state: ApplicationState) -> ApplicationState:
        """Until the page there says that it arrived (the extension reads it), or the user says so. A skip ends the run."""
        reply = interrupt({"kind": "needs_input", "task_id": state["task_id"], "questions": [_after_send(state)], "can_take_control": False, "notes": state.get("notes", [])}) or {}
        said = str((reply.get("answers") or {}).get(IN_YOUR_CHROME) or "")
        assert svc.own is not None
        if said == FROM_HERE and not svc.own.only_there(state.get("page_url") or state["url"]):
            svc.own.forget()
            return persist(state, {"status": "awaiting_approval", "from_here": True})
        if stance(said) != "yes":
            return persist(state, {"status": IN_YOUR_CHROME})
        svc.own.forget()
        return _sent(state, PageSnapshot(url=state.get("page_url") or state["url"], title="", roots=[], raw=""), True)

    def review(state: ApplicationState) -> ApplicationState:
        model_keys = set(state.get("hinted_by_model", []))
        filled = state.get("filled", [])
        reply = interrupt({
            "kind": "approve_submit",
            "task_id": state["task_id"],
            "company": state.get("company", ""),
            "role": state.get("title", ""),
            "website": urlsplit(state.get("page_url") or state["url"]).hostname,
            "page_url": state.get("page_url"),
            "page_heading": state.get("page_heading"),
            "submit_label": state.get("submit_label"),
            "resume": {"label": state.get("resume_label"), "ordered": bool(state.get("resume_ordered")),
                       "file": state.get("uploaded_file") if state.get("attached_now") is None
                       else ", ".join(state["attached_now"]) or None},
            "empty": state.get("empty", []),  # every field left empty or skipped, required or not
            "on_page": state.get("on_page", []),  # values already on the page that the agent didn't type
            "filled": [{**f, "check": why} if (why := _why_check(state, f)) else f for f in filled],
            # Agreed to by the same press that sends, and put on the form only after it.
            "agree": [{"label": a["label"], "value": a["value"], "done": a["done"]} for a in state.get("to_agree", [])],
            "generated": {r: g for r, g in state.get("generated", {}).items() if g.get("answer")},
            "uncertain": [f for f in filled if f.get("key") in model_keys or f["source"] == "generated"],
            "nonce": state.get("review_nonce"),
            "notes": state.get("notes", []),
        })
        if isinstance(reply, dict) and reply.get("approve") is None and reply.get("reread"):
            # The user had control of the agent's browser at the review. The page may have changed:
            # read it again and show a fresh review. This approval is used up.
            return {"status": "editing", "after_control": True, "handoff": reply.get("handoff"), "notes": [],
                    "events": _event(state, "review_reread")}
        edits = (reply or {}).get("answers") if isinstance(reply, dict) and reply.get("approve") is None else None
        if edits:
            # The user changed answers on the review screen (usually a drafted one). Type
            # them in and review again; this approval is used up either way.
            by_ref = {f["ref"]: f.get("key") or f["ref"] for f in filled}
            given = {by_ref.get(r, r): v for r, v in edits.items() if isinstance(v, str) and v.strip()}
            personal = {f.get("key") for f in filled if classify(FormField(f["ref"], "combobox", f["label"], None, None, None, False, False, False)).kind
                        is FieldKind.PROTECTED_ATTRIBUTE}
            return {"answers": {**state.get("answers", {}), **{k: v for k, v in given.items() if k not in personal}}, "status": "editing",
                    "declared": {**state.get("declared", {}), **{k: v for k, v in given.items() if k in personal}},
                    "events": _event(state, "review_edited", fields=len(given))}
        approved = bool(reply and reply.get("approve") is True and reply.get("nonce") == state.get("review_nonce"))
        return {"status": "approved" if approved else "cancelled", "events": _event(state, "review", approved=approved)}

    def after_review(state: ApplicationState) -> Literal["agree", "submit", "cancelled", "learn"]:
        if state.get("status") == "editing":
            return "learn"  # learns from a handoff, if there was one, then reads the page again
        if state.get("status") != "approved" or not state.get("submit_ref"):
            return "cancelled"
        return "agree" if any(not a["done"] for a in state.get("to_agree", [])) else "submit"

    async def agree(state: ApplicationState) -> ApplicationState:
        """The user read these statements on the review and pressed send: put them on the form, then send.

        The page must be exactly as it was reviewed before, and nothing but these boxes may have changed after.
        Anything else goes back to a new review.
        """
        pending = [a for a in state.get("to_agree", []) if not a["done"]]
        snap = await gateway.snapshot()
        if review_digest(snap, state["submit_ref"], attached_files(await gateway.console())) != state.get("review_digest"):
            return persist(state, {"status": "changed_since_review", "events": _event(state, "changed_since_review", reason="before agreeing")})
        fields = usable_fields(snap, gateway.allowed_hosts)[0]
        groups = {g.key: g for g in radio_groups(fields).values()}
        actions: list[FillAction] = []
        for a in pending:
            if a["role"] == "radiogroup":
                same = [g for g in groups.values() if normalize_label(g.label) == normalize_label(a["label"])]
                m = same[0].member(a["value"]) if len(same) == 1 else None
                actions += [FillAction(m.ref, m.label, "radio", "true", None, AGREED, question=a["label"])] if m else []
            else:
                same = [f for f in fields if f.role == a["role"] and normalize_label(f.label) == normalize_label(a["label"])]
                same = [f for f in same if f.ref == a["ref"]] or same
                actions += [FillAction(same[0].ref, same[0].label, _field_type(a["role"]), a["value"], None, AGREED)] if len(same) == 1 else []
        report = await fill_these(gateway, actions, fields, profile)
        touched = {x.ref for x in actions}
        if report.mismatches or len(actions) < len(pending):
            missed = [a["label"][:80] for a in pending if not any(x.shown[0] and normalize_label(x.shown[0]) == normalize_label(a["label"]) for x in report.filled)]
            return persist(state, {"status": "changed_since_review", "by_hand": [*state.get("by_hand", []), *(a["key"] for a in pending)],
                                   "notes": [f"I couldn't put your agreement on the form: {'; '.join(missed)[:200]}"],
                                   "events": _event(state, "agree_failed", statements=len(missed))})
        after = report.snapshot or await gateway.snapshot()
        rest = lambda s: [s.url, s.headings(), [[f.section, f.label, f.role, f.value, f.display, f.checked] for f in s.form_fields()  # noqa: E731
                                                if f.ref not in touched]]
        button = after.by_ref(state["submit_ref"])
        done = {"to_agree": [{**a, "done": True} for a in state.get("to_agree", [])]}
        if button is None or rest(after) != rest(snap):
            return persist(state, {**done, "status": "changed_since_review", "events": _event(state, "changed_since_review", reason="after agreeing")})
        return {**done, "status": "approved", "review_digest": review_digest(after, state["submit_ref"], attached_files(await gateway.console())),
                "filled": [*state.get("filled", []), *({"ref": a["ref"], "key": a["key"], "label": a["label"], "value": a["value"], "source": AGREED} for a in pending)],
                "events": _event(state, "agreed", statements=len(pending))}

    def after_agree(state: ApplicationState) -> Literal["submit", "fill_known"]:
        return "submit" if state.get("status") == "approved" else "fill_known"

    async def submit(state: ApplicationState) -> ApplicationState:
        task_id, nonce = state["task_id"], state["review_nonce"]
        # First, before touching the browser: did an earlier run of this node
        # already click? LangGraph re-runs a node that crashed, so this check
        # is what keeps a crash after the click from becoming a second submit.
        if gateway.ledger.attempted(task_id, nonce):
            return persist(state, {"status": "submitted_unconfirmed",
                                   "events": _event(state, "submit_attempt_found",
                                                    reason="a submit click was already attempted for this approval; "
                                                           "check the employer's site or mail before trying again")})
        approval = Approval(task_id=task_id, page_url=state.get("page_url"), target_ref=state["submit_ref"],
                            digest=state.get("review_digest") or "", nonce=nonce)
        state = {**state, "sent_from": (await gateway.snapshot()).text_content()[:30000]}
        try:
            await gateway.submit(state["submit_ref"], state.get("submit_label") or "Submit", approval)
        except PageChangedSinceReview as exc:
            # Nothing was clicked. Read the page again and ask for a fresh approval.
            return persist(state, {"status": "changed_since_review",
                                   "events": _event(state, "changed_since_review", reason=str(exc))})
        except SubmitAlreadyAttempted:
            return persist(state, {"status": "submitted_unconfirmed",
                                   "events": _event(state, "submit_attempt_found",
                                                    reason="a submit click was already attempted for this approval")})
        return {"sent_from": state["sent_from"], **await _what_now(state)}

    async def _what_now(state: ApplicationState) -> ApplicationState:
        """After send, or after the user did something on the page: what the site says, and what follows from it.
        Send is never pressed again for this approval, and a form that may still need the user is never left."""
        said, after, why = await _site_answer(state)
        if said in {"human_check", "code", "unclear"}:
            status = {"human_check": "human_check", "code": "site_code", "unclear": "site_unclear"}[said]
            await gateway.bring_to_front()
            return persist(state, {"status": status, "site_said": why, "events": _event(state, status, after_submit=True, page=why)})
        if said == "not_from_here" and svc.own is not None and state.get("own_boxes"):
            return persist(state, {"status": "to_your_chrome", "site_said": why, "events": _event(state, "refused_by_site", page=why)})
        if said == "not_from_here":
            return persist(state, {"status": "refused_by_site", "site_said": why, "events": _event(state, "refused_by_site", page=why)})
        if said == "refused":
            # The form is still there and says what is wrong, so nothing was sent. Fill, and ask for a new approval.
            return persist(state, {"status": "changed_since_review", "notes": [f"The site didn't take the form yet: {why}"],
                                   "events": _event(state, "site_refused_form", reason=why)})
        return _sent(state, after, True)

    async def _site_answer(state: ApplicationState) -> tuple[str, PageSnapshot, str]:
        """What the site says after send: confirmed, human_check, code (it mailed one), not_from_here (it doesn't take the
        app's browser), refused (with what is wrong) or unclear; and the words that are new on the page."""
        before = state.get("page_url") or state["url"]
        after = PageSnapshot(url=before, title="", roots=[], raw="")
        known = {" ".join(x.split()) for x in state.get("sent_from", "").splitlines()}
        new = ""
        for look in range(SEND_LOOKS):
            if look:
                activity.say("Waiting for the site's answer")
                await gateway.settle(SEND_PAUSE)
            try:
                after = await gateway.snapshot()
            except PageDidNotLoad:
                continue
            moved = _path_of(after.url) != _path_of(before)
            lines = [y for x in after.text_content().splitlines() if (y := " ".join(x.split())) and y not in known and re.search(r"[^\W\d_]{2}", y)]
            new = " / ".join(dict.fromkeys(lines))[:300]
            if says_it_arrived(after, before):
                return "confirmed", after, new
            if m := _NOT_FROM_HERE.search(" ".join(lines)):
                return "not_from_here", after, next((x for x in lines if m.group(0).lower() in x.lower()), new)[:300]
            if (check := GenericAdapter().detect_blocker(after)) and check.kind == "challenge":
                return "human_check", after, ""
            if _CODE_ASKED.search(" ".join(lines)):
                return "code", after, new
            wrong = [f.label or f.group or "a box" for f in after.form_fields() if f.invalid]
            if look >= min(WRONG_LOOKS, SEND_LOOKS - 1) and wrong and not moved:
                return "refused", after, ", ".join(dict.fromkeys(_plain_label(w) for w in wrong))[:200]
        return "unclear", after, new

    def _sent(state: ApplicationState, after: PageSnapshot, confirmed: bool) -> ApplicationState:
        status = "submitted" if confirmed else "submitted_unconfirmed"
        if svc.conn is not None and state.get("job_id"):
            app_row = svc.conn.execute("SELECT id FROM applications WHERE task_id = %s", (state["task_id"],)).fetchone()
            if app_row:
                generated = state.get("generated", {})
                for f in state.get("filled", []):
                    svc.conn.execute(
                        "INSERT INTO application_answers (application_id, field_label, answer, source, evidence) "
                        "VALUES (%s, %s, %s, %s, %s)",
                        (app_row["id"], f["label"], f["value"], f["source"],
                         Jsonb(generated.get(f["ref"], {}).get("evidence", []))))
                svc.conn.commit()
        return persist(state, {"status": status, "events": _event(state, status, page_url=after.url)})

    async def after_check(state: ApplicationState) -> ApplicationState:
        """Send was pressed once. The user does what only they can (the site's human check, the code it mailed) or says
        whether it went through; then see what the page says."""
        reply = interrupt({"kind": "needs_input", "task_id": state["task_id"], "questions": [_after_send(state)],
                           "can_take_control": True, "notes": state.get("notes", [])}) or {}
        answer = stance(str((reply.get("answers") or {}).get("after_send") or "")) if state.get("status") == "site_unclear" else None
        if answer == "yes":
            return _sent(state, await gateway.snapshot(), True)
        if answer == "no":
            return persist(state, {"status": "not_sent", "events": _event(state, "not_sent", page=state.get("site_said", ""))})
        return await _what_now(state)

    def after_submit(state: ApplicationState) -> Literal["fill_known", "after_check", "hand_over", "__end__"]:
        if state.get("status") == "to_your_chrome":
            return "hand_over"
        if state.get("status") in AFTER_SEND:
            return "after_check"
        return "fill_known" if state.get("status") == "changed_since_review" else END

    def cancelled(state: ApplicationState) -> ApplicationState:
        reason = "no single submit button found" if state.get("status") == "approved" else "not approved"
        return persist(state, {"status": "cancelled", "events": _event(state, "cancelled", reason=reason)})

    def stuck(state: ApplicationState) -> ApplicationState:
        return persist(state, {"status": "stuck",
                               "events": _event(state, "stuck", questions=len(state.get("questions", [])))})

    def duplicate(state: ApplicationState) -> ApplicationState:
        return {"status": "duplicate"}

    g = StateGraph(ApplicationState)
    for name, fn in [("open_page", pausable(open_page)), ("fill_known", pausable(fill_known)), ("ask_user", ask_user),
                     ("learn", learn), ("next_step", pausable(next_step)), ("paused", paused),
                     ("prepare_review", pausable(prepare_review)), ("review", review), ("agree", pausable(agree)), ("submit", pausable(submit)),
                     ("hand_over", hand_over), ("in_your_chrome", in_your_chrome), ("after_check", after_check), ("cancelled", cancelled), ("stuck", stuck), ("duplicate", duplicate)]:
        g.add_node(name, fn)
    g.add_edge(START, "open_page")
    g.add_conditional_edges("open_page", unless_paused(after_open),
                            {"fill_known": "fill_known", "duplicate": "duplicate", "paused": "paused", END: END})
    g.add_conditional_edges("fill_known", unless_paused(route),
                            {"ask_user": "ask_user", "prepare_review": "prepare_review", "next_step": "next_step", "after_check": "after_check",
                             "stuck": "stuck", "fill_known": "fill_known", "paused": "paused", END: END})
    g.add_conditional_edges("next_step", unless_paused(after_next),
                            {"fill_known": "fill_known", "ask_user": "ask_user", END: END, "paused": "paused"})
    g.add_edge("ask_user", "learn")
    g.add_edge("paused", "learn")
    g.add_edge("learn", "fill_known")
    g.add_conditional_edges("prepare_review", unless_paused(before_review), {"review": "review", "hand_over": "hand_over", "paused": "paused"})
    g.add_edge("hand_over", "in_your_chrome")
    g.add_conditional_edges("in_your_chrome", lambda s: END if s.get("status") in OVER_AFTER_SEND else "review" if s.get("from_here") else "in_your_chrome",
                            {"in_your_chrome": "in_your_chrome", "review": "review", END: END})
    g.add_conditional_edges("review", after_review, {"agree": "agree", "submit": "submit", "cancelled": "cancelled", "learn": "learn"})
    g.add_conditional_edges("agree", unless_paused(after_agree), {"submit": "submit", "fill_known": "fill_known", "paused": "paused"})
    g.add_conditional_edges("submit", unless_paused(after_submit),
                            {"fill_known": "fill_known", "after_check": "after_check", "hand_over": "hand_over", END: END, "paused": "paused"})
    g.add_conditional_edges("after_check", after_submit, {"after_check": "after_check", "fill_known": "fill_known", "hand_over": "hand_over", END: END})
    for end in ("cancelled", "stuck", "duplicate"):
        g.add_edge(end, END)
    return g.compile(checkpointer=checkpointer)
