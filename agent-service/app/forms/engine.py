"""Observe -> plan -> batch fill -> verify, with one bounded retry."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from urllib.parse import urlsplit

from app.browser.gateway import BrowserGateway
from app.browser.policy import host_allowed
from app.browser.snapshot import FormField, PageSnapshot
from app.core.errors import DomainNotApproved, PolicyViolation, ToolCallFailed
from app.forms.planner import FillAction, FillPlan, Hint, build_plan
from app.forms.verify import Mismatch, verify_fill
from app.profile.models import CandidateProfile


@dataclass(slots=True)
class FillReport:
    plan: FillPlan
    filled: list[FillAction] = field(default_factory=list)
    mismatches: list[Mismatch] = field(default_factory=list)
    snapshot: PageSnapshot | None = None
    browser_calls: int = 0
    llm_calls: int = 0  # the deterministic path makes none; kept so benchmarks can prove it
    seconds: float = 0.0
    fill_error: str | None = None


def frame_host(f: FormField) -> str | None:
    return (urlsplit(f.frame_url).hostname or "").lower() if f.frame_url else None


def usable_fields(snap: PageSnapshot, allowed_hosts: frozenset[str]) -> tuple[list[FormField], list[FormField]]:
    """Split fields into those we may fill and those inside frames from hosts the user hasn't approved.

    Raises when the page's only form fields sit in such frames, so the user is
    asked to approve the frame's host (or open the form's own page) instead of
    the agent typing candidate data into someone else's document.
    """
    ok: list[FormField] = []
    foreign: list[FormField] = []
    for f in snap.form_fields():
        if f.frame_url is None:
            ok.append(f)
        elif (host := frame_host(f)) and host_allowed(host, allowed_hosts):
            ok.append(f)
        else:
            foreign.append(f)
    if foreign and not ok:
        host = next((frame_host(f) for f in foreign if frame_host(f)), None)
        if host:
            raise DomainNotApproved(f"The form is inside a frame from {host}, which you haven't approved",
                                    detail={"host": host, "url": foreign[0].frame_url})
        raise PolicyViolation("The form is inside a frame whose address the browser doesn't report")
    return ok, foreign


async def fill_known_fields(
    gateway: BrowserGateway,
    profile: CandidateProfile,
    extra_actions: list[FillAction] | None = None,
    *,
    hints: dict[str, Hint] | None = None,
    snapshot: PageSnapshot | None = None,
    max_attempts: int = 2,
) -> FillReport:
    started = time.perf_counter()
    calls_before = len(gateway.metrics)

    snap = snapshot or await gateway.snapshot()
    fields, _ = usable_fields(snap, gateway.allowed_hosts)
    plan = build_plan(fields, profile, hints)
    extra = list(extra_actions or [])
    extra_refs = {a.ref for a in extra}
    pending = [a for a in plan.actions if a.ref not in extra_refs] + extra
    report = FillReport(plan=plan, snapshot=snap)

    for _ in range(max_attempts):
        if not pending:
            break
        try:
            await gateway.fill_fields([a.to_mcp() for a in pending])
        except ToolCallFailed as exc:
            # fill_form stops at the first bad field; the snapshot shows what landed.
            report.fill_error = str(exc)
        snap = await gateway.snapshot()
        mismatches = verify_fill(pending, snap.form_fields())
        bad = {m.action.ref for m in mismatches}
        report.filled.extend(a for a in pending if a.ref not in bad)
        report.mismatches = mismatches
        report.snapshot = snap
        pending = [m.action for m in mismatches if m.reason != "field no longer on the page"]

    report.browser_calls = len(gateway.metrics) - calls_before
    report.seconds = time.perf_counter() - started
    return report
