"""Turn observed form fields plus verified candidate facts into a fill plan.

The planner is pure: no browser, no model, no database. That makes it fast,
deterministic and easy to test, and it means the LLM is never consulted for a
field that code can decide.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum

from app.browser.snapshot import FormField
from app.forms.classifier import Classification, FieldKind, classify, normalize_label
from app.matching.places import same_place
from app.profile.models import CandidateFact, CandidateProfile, FactKey

# Value types accepted by Playwright MCP's browser_fill_form.
_MCP_FIELD_TYPE = {
    "textbox": "textbox",
    "searchbox": "textbox",
    "spinbutton": "textbox",
    "combobox": "combobox",
    "listbox": "combobox",
    "checkbox": "checkbox",
    "switch": "checkbox",
    "radio": "radio",
    "slider": "slider",
}


class Outcome(StrEnum):
    FILL = "fill"
    ALREADY_CORRECT = "already_correct"
    NEEDS_APPROVAL = "needs_approval"  # verified but sensitive: user approves this value here
    NEEDS_USER = "needs_user"  # we lack a verified answer
    USER_ONLY = "user_only"  # credentials, declarations, protected attributes
    NEEDS_GENERATION = "needs_generation"  # open question: evidence-based draft, then user review
    UPLOAD = "upload"
    SKIPPED = "skipped"  # nothing to do (disabled, unrelated skill box)


@dataclass(frozen=True, slots=True)
class FillAction:
    ref: str
    label: str
    field_type: str
    value: str
    key: FactKey | None
    source: str
    question: str = ""  # the group a radio button answers: the review shows "Willing to relocate?  Yes", not "Yes  true"

    @property
    def shown(self) -> tuple[str, str]:
        """(label, value) as a person reads it."""
        return (self.question, self.label) if self.question else (self.label, self.value)

    def to_mcp(self) -> dict[str, str]:
        return {"target": self.ref, "name": self.label or self.ref, "type": self.field_type, "value": self.value}


@dataclass(frozen=True, slots=True)
class Decision:
    field: FormField
    classification: Classification
    outcome: Outcome
    reason: str
    action: FillAction | None = None


@dataclass(slots=True)
class FillPlan:
    decisions: list[Decision] = field(default_factory=list)

    @property
    def actions(self) -> list[FillAction]:
        return [d.action for d in self.decisions if d.outcome is Outcome.FILL and d.action]

    def by_outcome(self, outcome: Outcome) -> list[Decision]:
        return [d for d in self.decisions if d.outcome is outcome]

    @property
    def blocking(self) -> list[Decision]:
        """Required fields the agent cannot complete on its own."""
        waiting = {Outcome.NEEDS_USER, Outcome.USER_ONLY, Outcome.NEEDS_APPROVAL, Outcome.NEEDS_GENERATION}
        return [d for d in self.decisions if d.outcome in waiting and d.field.required]


# --------------------------------------------------------------------------- values


def _duration_days(text: str) -> int | None:
    t = normalize_label(text)
    if re.search(r"\b(immediate|immediately|serving|0 days?)\b", t):
        return 0
    m = re.fullmatch(r"(\d+)\s*(day|days|week|weeks|month|months)", t)
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    return n * (1 if unit.startswith("day") else 7 if unit.startswith("week") else 30)


def _experience_range(text: str) -> tuple[float, float] | None:
    # Not normalize_label: it strips '-' and '<', which carry the range here.
    t = re.sub(r"\s+", " ", text.lower()).strip()
    t = re.sub(r"\b(years?|yrs?)\b", "", t).replace("–", "-").strip()
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:-|to)\s*(\d+(?:\.\d+)?)", t):
        return float(m.group(1)), float(m.group(2))
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)\s*\+", t):
        return float(m.group(1)), float("inf")
    if m := re.fullmatch(r"(?:less than|under|<)\s*(\d+(?:\.\d+)?)", t):
        return 0.0, float(m.group(1)) - 1e-9
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)", t):
        return float(m.group(1)), float(m.group(1))
    return None


_PLACE_KEYS = frozenset({FactKey.CURRENT_CITY, FactKey.PREFERRED_LOCATIONS})


def match_option(fact: CandidateFact, options: tuple[str, ...]) -> tuple[str | None, str]:
    """Pick exactly one option for a fact, or explain why not."""
    real = [o for o in options if normalize_label(o) not in {"", "select", "select one", "choose", "please select", "--"}]
    value = fact.value

    if fact.key is FactKey.NOTICE_PERIOD_DAYS and isinstance(value, (int, float)):
        hits = [o for o in real if _duration_days(o) == int(value)]
    elif fact.key is FactKey.TOTAL_EXPERIENCE_YEARS and isinstance(value, (int, float)):
        hits = []
        for o in real:
            rng = _experience_range(o)
            if rng and rng[0] <= float(value) <= rng[1]:
                hits.append(o)
    elif isinstance(value, bool):
        wanted = "yes" if value else "no"
        hits = [o for o in real if normalize_label(o) == wanted]
    elif isinstance(value, list):
        # First stated preference that the form offers.
        for preferred in value:
            hits = [o for o in real if normalize_label(o) == normalize_label(preferred)] or \
                ([o for o in real if same_place(o, preferred)] if fact.key in _PLACE_KEYS else [])
            if hits:
                break
        else:
            hits = []
    else:
        hits = [o for o in real if normalize_label(o) == normalize_label(str(value))]
        if not hits and fact.key in _PLACE_KEYS:
            hits = [o for o in real if same_place(o, str(value))]  # "Bangalore" for a verified "Bengaluru"
        if not hits and fact.key is FactKey.COUNTRY:
            # "India (+91)" for "India", but not "British Indian Ocean Territory (+246)".
            plain = lambda t: re.sub(r"\s+", " ", re.sub(r"\+?\d+", " ", normalize_label(t))).strip()  # noqa: E731
            hits = [o for o in real if plain(o) == plain(str(value))]

    if len(hits) == 1:
        return hits[0], "exact option match"
    if not hits:
        return None, f"no option matches the verified value {value!r}"
    return None, f"value {value!r} matches several options {hits!r}"


_UNIT_IN_LABEL = re.compile(r"\b(?:in|no\.? of|number of|#)\s*(days?|weeks?|months?)\b|\((days?|weeks?|months?)\)", re.I)
_DAYS_PER = {"day": 1, "week": 7, "month": 30}


def _notice_text(days: int, field_: FormField) -> str | None:
    """"30" for "Notice Period (in days)" or a number box, "30 days" for a plain text box.

    A label that asks in weeks or months gets the converted number only when it is exact
    (28 days -> 4 weeks); otherwise the user is asked rather than given a rounded figure.
    """
    unit = _UNIT_IN_LABEL.search(" ".join(x for x in (field_.label, field_.placeholder or "") if x))
    if unit:
        per = _DAYS_PER[(unit.group(1) or unit.group(2)).lower().rstrip("s")]
        return str(days // per) if days % per == 0 else None
    return str(days) if field_.role == "spinbutton" else f"{days} days"


def national_number(phone: str) -> str:
    """"+91 98765 43210" without its country code, for a form that has a separate box for the code."""
    text = phone.strip()
    if m := re.match(r"\+\d{1,3}[\s-]+(\d.*)", text):
        return m.group(1)
    digits = re.sub(r"\D", "", text)
    return digits[2:] if text.startswith("+91") and len(digits) == 12 else text


_DIAL_CODE_LABEL = re.compile(r"\b(country|dial(ling|ing)?|phone|mobile|isd|std) (country )?code\b|^code$")
_PHONE_GROUP = re.compile(r"\b(phone|mobile|telephone|contact number)\b")


def dial_code_beside(phone: FormField, fields: list[FormField]) -> bool:
    """Does the form have its own box for the phone's country code?"""
    near = phone.section or phone.group or ""
    for f in fields:
        if f.role not in {"combobox", "listbox"}:
            continue
        label = normalize_label(f.label)
        if _DIAL_CODE_LABEL.search(label) or (
                label in {"country", "country region"} and _PHONE_GROUP.search(normalize_label(near))
                and (f.section or f.group) == (phone.section or phone.group)):
            return True
    return False


def _format_text(fact: CandidateFact, field_: FormField) -> str | None:
    value = fact.value
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, list):
        return ", ".join(value)
    if fact.key is FactKey.NOTICE_PERIOD_DAYS and isinstance(value, (int, float)):
        return _notice_text(int(value), field_)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _values_equal(current: str | None, wanted: str) -> bool:
    return current is not None and normalize_label(current) == normalize_label(wanted)


# --------------------------------------------------------------------------- planning


def _fact_for(key: FactKey, profile: CandidateProfile) -> CandidateFact | None:
    fact = profile.fillable(key)
    if fact is not None:
        return fact
    parts = profile.derived_name_parts()
    source = profile.get(FactKey.FULL_NAME)
    if parts and source and key in {FactKey.FIRST_NAME, FactKey.LAST_NAME}:
        value = parts[0] if key is FactKey.FIRST_NAME else parts[1]
        return CandidateFact(key=key, value=value, status=source.status, source=f"derived:{source.source}")
    return None


def _decide_fact(f: FormField, c: Classification, profile: CandidateProfile, *, code_beside: bool = False) -> Decision:
    assert c.key is not None
    fact = _fact_for(c.key, profile)
    if fact is None:
        status = profile.get(c.key)
        why = "no verified value" if status is None else f"value is {status.status.value}, not verified"
        return Decision(f, c, Outcome.NEEDS_USER, why)

    field_type = _MCP_FIELD_TYPE.get(f.role)
    if field_type is None:
        return Decision(f, c, Outcome.NEEDS_USER, f"unsupported control role {f.role!r}")

    if f.is_choice:
        option, why = match_option(fact, f.options)
        if option is None:
            return Decision(f, c, Outcome.NEEDS_USER, why)
        value = option
    elif field_type == "checkbox":
        if not isinstance(fact.value, bool):
            return Decision(f, c, Outcome.NEEDS_USER, "checkbox needs a yes/no fact")
        value = "true" if fact.value else "false"
    else:
        text = _format_text(fact, f)
        if text is None:
            return Decision(f, c, Outcome.NEEDS_USER, "value cannot be formatted for this field")
        if c.key is FactKey.PHONE and code_beside:
            text = national_number(text)
        if f.role == "spinbutton" and not re.fullmatch(r"-?\d+(\.\d+)?", text):
            return Decision(f, c, Outcome.NEEDS_USER, f"numeric field but value is {text!r}")
        value = text

    action = FillAction(f.ref, f.label, field_type, value, c.key, fact.source)
    current = (f.value or f.display) if field_type != "checkbox" else ("true" if f.checked is True else "false")
    if _values_equal(current, value):
        return Decision(f, c, Outcome.ALREADY_CORRECT, "field already holds the verified value", action)
    if fact.sensitive:
        return Decision(f, c, Outcome.NEEDS_APPROVAL, "sensitive value, needs approval for this application", action)
    return Decision(f, c, Outcome.FILL, f"verified {c.key.value} from {fact.source}", action)


def _decide_skill(f: FormField, c: Classification, profile: CandidateProfile) -> Decision:
    fact = profile.fillable(FactKey.SKILLS)
    skills = {normalize_label(s) for s in fact.value} if fact and isinstance(fact.value, list) else set()
    if normalize_label(f.label) not in skills:
        return Decision(f, c, Outcome.SKIPPED, "not a verified skill; left unchanged")
    if f.checked is True:
        return Decision(f, c, Outcome.ALREADY_CORRECT, "verified skill already checked")
    action = FillAction(f.ref, f.label, "checkbox", "true", FactKey.SKILLS, fact.source if fact else "")
    return Decision(f, c, Outcome.FILL, "verified skill", action)


def _decide_radio_group(group: str, members: list[FormField], profile: CandidateProfile) -> list[Decision]:
    """Radios are classified by their group label and answered by option label."""
    probe = FormField(ref=members[0].ref, role="combobox", label=group, value=None, placeholder=None,
                      checked=None, disabled=False, required=any(m.required for m in members), invalid=False,
                      options=tuple(m.label for m in members))
    c = classify(probe)
    if c.kind is not FieldKind.FACT:
        outcome = Outcome.USER_ONLY if c.kind in {FieldKind.DECLARATION, FieldKind.PROTECTED_ATTRIBUTE,
                                                  FieldKind.CREDENTIAL} else Outcome.NEEDS_USER
        return [Decision(m, c, outcome, f"radio group {group!r}: {c.reason}") for m in members]
    decision = _decide_fact(probe, c, profile)
    results: list[Decision] = []
    for m in members:
        if decision.action and normalize_label(m.label) == normalize_label(decision.action.value):
            if m.checked is True:
                results.append(Decision(m, c, Outcome.ALREADY_CORRECT, "radio already selected"))
            else:
                act = FillAction(m.ref, m.label, "radio", "true", c.key, decision.action.source, question=group)
                outcome = Outcome.NEEDS_APPROVAL if decision.outcome is Outcome.NEEDS_APPROVAL else Outcome.FILL
                results.append(Decision(m, c, outcome, decision.reason, act))
        elif decision.action is None:
            results.append(Decision(m, c, decision.outcome, decision.reason))
        else:
            results.append(Decision(m, c, Outcome.SKIPPED, "other option in the group"))
    return results


Hint = FactKey | str  # a FactKey, "user_only" or "open_question" (from the model or the field inventory)

# A field's section (fieldset legend, named group or region) decides whose
# details it asks for. Someone else's section is never filled with the
# applicant's facts, and a section we don't recognise is asked about.
_OTHER_PERSON_SECTION = re.compile(
    r"\b(emergency|references?|referees?|referr(al|er|ed)|next of kin|spouse|partner|parents?|guardians?|father|"
    r"mother|family|nominee|dependa?ents?|relatives?|manager|supervisor|recruiter|hiring|friend|witness|"
    r"contact person|someone else|other person)\b")
_APPLICANT_SECTION = re.compile(
    r"\b(personal|contact|phone|mobile|telephone|e ?mail|your|you|applicant|candidate|basic|profile|about|my|application|apply|resume|cv|"
    r"education|experience|employment|work|links|social|address|location|identity|details|information|general|"
    r"preferences|availability|compensation|salary|questions|additional|voluntary|self identification|eeo)\b")


def section_owner(section: str | None) -> str:
    """'applicant', 'other' or 'unknown' for a field's section name ('applicant' when there is none)."""
    if not section:
        return "applicant"
    text = normalize_label(section)
    if _OTHER_PERSON_SECTION.search(text):
        return "other"
    return "applicant" if _APPLICANT_SECTION.search(text) else "unknown"


def _foreign_section(f: FormField) -> str | None:
    """The reason to ask instead of filling, when the field sits in someone else's or an unknown section."""
    section = f.section
    if f.role in {"radio", "checkbox"} and section == f.group:
        return None  # the fieldset is the question itself ("Do you require sponsorship?")
    if not section and f.heading and section_owner(f.heading) == "other":
        # No named group, but the nearest heading above says whose details these are
        # ("Emergency contact" as an <h3>). A heading that doesn't name another person
        # (often the job title) is not treated as unknown: it would ask about every field.
        return f"field is under the heading {f.heading!r}, which asks about someone else"
    owner = section_owner(section)
    if owner == "other":
        return f"field is in the {section!r} section, which asks about someone else"
    if owner == "unknown":
        return f"field is in the {section!r} section; tell me whose details it asks for"
    return None


def build_plan(fields: list[FormField], profile: CandidateProfile, hints: dict[str, Hint] | None = None) -> FillPlan:
    """Plan every field. ``hints`` only apply to fields the rules left UNKNOWN.

    A hint can make the agent more cautious (user_only) or map an unknown
    field to a fact; it can never override a rule's decision, so a model
    can't turn a declaration into a fillable field.
    """
    hints = hints or {}
    plan = FillPlan()
    radio_groups: dict[str, list[FormField]] = {}
    label_counts: dict[str, int] = {}
    for f in fields:
        if f.role not in {"radio", "checkbox"}:
            label_counts[normalize_label(f.label)] = label_counts.get(normalize_label(f.label), 0) + 1

    for f in fields:
        if f.role == "radio" and f.group:
            radio_groups.setdefault(f.group, []).append(f)
            continue
        c = classify(f)
        if c.kind is FieldKind.UNKNOWN and f.ref in hints:
            hint = hints[f.ref]
            if isinstance(hint, FactKey):
                c = Classification(FieldKind.FACT, key=hint, reason=f"mapped to {hint.value} by hint, not by rule")
            elif hint == "user_only":
                c = Classification(FieldKind.DECLARATION, reason="hint: only you can answer this")
            elif hint == "open_question" and f.role == "textbox":
                c = Classification(FieldKind.FREE_TEXT_QUESTION, reason="hint: open question")
        if f.disabled:
            plan.decisions.append(Decision(f, c, Outcome.SKIPPED, "field is disabled"))
            continue
        if f.label and label_counts.get(normalize_label(f.label), 0) > 1 and c.kind is FieldKind.FACT:
            # Two "Name" boxes (candidate and referee, say): we can't tell which is which.
            plan.decisions.append(Decision(f, c, Outcome.NEEDS_USER, "label appears on several fields; ambiguous"))
            continue
        if c.kind in {FieldKind.FACT, FieldKind.SKILL_TOGGLE} and (why := _foreign_section(f)):
            plan.decisions.append(Decision(f, c, Outcome.NEEDS_USER, why))
            continue
        match c.kind:
            case FieldKind.FACT:
                plan.decisions.append(_decide_fact(f, c, profile, code_beside=c.key is FactKey.PHONE and
                                                   dial_code_beside(f, fields)))
            case FieldKind.SKILL_TOGGLE:
                plan.decisions.append(_decide_skill(f, c, profile))
            case FieldKind.RESUME_UPLOAD:
                plan.decisions.append(Decision(f, c, Outcome.UPLOAD, "resume upload; chosen by the resume selector"))
            case FieldKind.FREE_TEXT_QUESTION:
                plan.decisions.append(Decision(f, c, Outcome.NEEDS_GENERATION, c.reason))
            case FieldKind.CREDENTIAL | FieldKind.DECLARATION | FieldKind.PROTECTED_ATTRIBUTE:
                plan.decisions.append(Decision(f, c, Outcome.USER_ONLY, c.reason))
            case _:
                plan.decisions.append(Decision(f, c, Outcome.NEEDS_USER, c.reason))

    for group, members in radio_groups.items():
        if why := _foreign_section(members[0]):
            c = Classification(FieldKind.UNKNOWN, reason=why)
            plan.decisions.extend(Decision(m, c, Outcome.NEEDS_USER, why) for m in members)
            continue
        plan.decisions.extend(_decide_radio_group(group, members, profile))
    return plan
