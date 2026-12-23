"""Post-fill verification: read the page again and compare with the plan.

A fill tool returning success is not evidence. Playwright MCP's
browser_fill_form stops at the first failing field and some sites rewrite
values on blur (phone masks, date pickers), so only a fresh snapshot counts.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.browser.snapshot import FormField
from app.forms.classifier import normalize_label
from app.forms.planner import FillAction


@dataclass(frozen=True, slots=True)
class Mismatch:
    action: FillAction
    observed: str | None
    reason: str
    options: tuple[str, ...] = ()  # what a dropdown on the page offers, when it was read


def _digits(text: str) -> str:
    return "".join(ch for ch in text if ch.isdigit())


def _observed(field: FormField, action: FillAction) -> str | None:
    if action.field_type in {"checkbox", "radio"}:
        return "true" if field.checked is True else "false"
    return field.value


def _matches(action: FillAction, observed: str | None) -> bool:
    if observed is None:
        return False
    if normalize_label(observed) == normalize_label(action.value):
        return True
    # Phone inputs often re-format (+91 98765 43210 -> 9876543210). Accept only
    # when every digit we sent is still there, in order, and nothing was added.
    if action.key is not None and action.key.value == "phone":
        sent, seen = _digits(action.value), _digits(observed)
        return bool(sent) and (seen == sent or sent.endswith(seen) and len(seen) >= 10)
    return False


def verify_fill(actions: list[FillAction], after: list[FormField]) -> list[Mismatch]:
    by_ref = {f.ref: f for f in after}
    mismatches: list[Mismatch] = []
    for action in actions:
        field = by_ref.get(action.ref)
        if field is None:
            mismatches.append(Mismatch(action, None, "field no longer on the page"))
            continue
        observed = _observed(field, action)
        if not _matches(action, observed):
            mismatches.append(Mismatch(action, observed, "value on the page differs from the plan"))
        elif field.invalid:
            mismatches.append(Mismatch(action, observed, "page marks the field invalid"))
    return mismatches
