"""Observe -> plan -> batch fill -> verify, with one bounded retry."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from app.browser.gateway import BrowserGateway
from app.browser.snapshot import PageSnapshot
from app.core.errors import ToolCallFailed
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
    plan = build_plan(snap.form_fields(), profile, hints)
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
