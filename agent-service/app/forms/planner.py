"""Turn observed form fields plus verified candidate facts into a fill plan.

The planner is pure: no browser, no model, no database. That makes it fast,
deterministic and easy to test, and it means the LLM is never consulted for a
field that code can decide.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from app.browser.snapshot import FormField
from app.forms.choices import heard_option, lakhs, match_option, real_options, same_stance
from app.forms.classifier import Classification, FieldKind, classify, normalize_label
from app.forms.topics import Ask, names_another_country, plain, stance
from app.matching.places import country_of, mentions, pick_city, places_in, same_place, state_of
from app.profile.models import CandidateFact, CandidateProfile, FactKey

__all__ = ["Decision", "FillAction", "FillPlan", "Hint", "JobContext", "Outcome", "build_plan", "match_option", "real_options", "section_owner", "twins"]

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
    NEEDS_APPROVAL = "needs_approval"  # saved, but the app isn't sure it is true for this form: the user confirms it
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
    # For a dropdown whose choices are read only when it opens: which of them says this value.
    choose: Callable[[tuple[str, ...]], str | None] | None = field(default=None, compare=False)
    otherwise: str | None = None  # what to take when the list doesn't have the value: "Other" for a university

    @property
    def shown(self) -> tuple[str, str]:
        """(label, value) as a person reads it."""
        return (self.question, self.label) if self.question else (self.label, self.value)

    def to_mcp(self) -> dict[str, str]:
        return {"target": self.ref, "name": self.label or self.ref, "type": self.field_type, "value": self.value}


@dataclass(frozen=True, slots=True)
class JobContext:
    """What is known about the job this form is for. Some questions are answered by it, not by one saved fact."""

    company: str = ""
    place: str = ""  # as the posting says it
    found_by_app: bool = False  # in the company's own public list of open jobs
    employers: tuple[str, ...] = ()  # everywhere the user has worked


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


def _pay_text(value: object, field_: FormField) -> str | None:
    """"6.54" where the form says lakhs or LPA, "654000" where it asks for rupees, "6.54 LPA" where it says nothing."""
    amount = lakhs(value)
    if amount is None:
        return str(value)
    asked = " ".join(x for x in (field_.label, field_.placeholder or "") if x).lower()
    short = f"{amount:g}"
    if re.search(r"\blpa\b|\blakhs?\b|\blacs?\b", asked):
        return short
    if re.search(r"\binr\b|₹|\brs\.?\b|\brupees?\b", asked):
        return str(round(amount * 100_000))
    return None if field_.role == "spinbutton" else f"{short} LPA"


def _format_text(fact: CandidateFact, field_: FormField, profile: CandidateProfile) -> str | None:
    value = fact.value
    asked = plain(field_.label)
    if fact.key in {FactKey.CURRENT_CTC, FactKey.EXPECTED_CTC}:
        return _pay_text(value, field_)
    if fact.key is FactKey.CURRENT_CITY and re.search(r"\b(?:state|country)\b", asked):
        more = [profile.fillable(k) for k in (FactKey.STATE, FactKey.COUNTRY) if k.value in asked or k is FactKey.COUNTRY]
        return ", ".join([str(value), *(str(m.value) for m in more if m)])
    if fact.key is FactKey.NOTICE_PERIOD_DAYS and isinstance(value, (int, float)) and "notice" not in asked and re.search(r"\b(?:date|when)\b", asked):
        return "As soon as I can" if value == 0 else f"{int(value)} days after an offer, my notice period"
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
    if key is FactKey.STATE and (city := profile.fillable(FactKey.CURRENT_CITY)) and (state := state_of(str(city.value))):
        return CandidateFact(key=key, value=state, status=city.status, source=f"your city: {city.source}")
    if key is FactKey.COUNTRY and (city := profile.fillable(FactKey.CURRENT_CITY)) and (country := country_of(str(city.value))):
        return CandidateFact(key=key, value=country, status=city.status, source=f"your city: {city.source}")
    return None


def _home_country(profile: CandidateProfile) -> str | None:
    country, city = profile.fillable(FactKey.COUNTRY), profile.fillable(FactKey.CURRENT_CITY)
    return str(country.value) if country else country_of(str(city.value)) if city else None


def _not_sure(key: FactKey, fact: CandidateFact, f: FormField, profile: CandidateProfile, job: JobContext) -> str | None:
    """Why a saved answer may not be true for this form, so the user confirms it, or None."""
    if key in {FactKey.WORK_AUTHORIZATION, FactKey.VISA_SPONSORSHIP}:
        home = _home_country(profile)
        if home is None or names_another_country(f.label, home):
            return "your saved answer is about the country you live in, and this asks about another one"
        if plain(home) not in plain(f.label).split() and country_of(job.place) != home and "residen" not in plain(f.label) and "live" not in plain(f.label):
            return f"I couldn't tell if this job is in {home}"
    if key is FactKey.KNOWS_SOMEONE and stance(str(fact.value)) != "no":
        return "you said you know someone at a company; check it for this one"
    if key is FactKey.OFFICE_WORK and (named := places_in(f.label)) and not _known_place(named, profile):
        return f"the office is in {named[0].title()}"
    return None


def _known_place(named: list[str], profile: CandidateProfile) -> bool:
    """Is one of these where the user lives or said they want to work?"""
    city, wanted = profile.fillable(FactKey.CURRENT_CITY), profile.fillable(FactKey.PREFERRED_LOCATIONS)
    mine = [str(city.value)] if city else []
    mine += [str(x) for x in wanted.value] if wanted and isinstance(wanted.value, list) else []
    return any(same_place(n, m) or mentions(m, n) for n in named for m in mine)


def _moving(f: FormField, profile: CandidateProfile) -> CandidateFact | None:
    """"Are you open to relocating to Pune?" when Pune is on the user's own list of cities: yes."""
    named = places_in(f.label)
    said = profile.fillable(FactKey.WILLING_TO_RELOCATE)
    if named and _known_place(named, profile):
        wanted = profile.fillable(FactKey.PREFERRED_LOCATIONS) or profile.fillable(FactKey.CURRENT_CITY)
        return CandidateFact(key=FactKey.WILLING_TO_RELOCATE, value="Yes", status=wanted.status, source=f"your cities: {wanted.source}")
    return None if named else said


def _best_places(fact: CandidateFact, f: FormField, job: JobContext) -> CandidateFact:
    """The user's cities for this job: the one the job is in comes first, and alone where the form takes a single answer in words."""
    if not isinstance(fact.value, list):
        return fact
    here = [x for x in fact.value if mentions(job.place, x) or any(same_place(n, x) for n in places_in(f.label))]
    first = here[:1] if here and not f.is_choice else [*here, *(x for x in fact.value if x not in here)]
    if f.role in {"combobox", "listbox"} and not f.options:
        first = first[:1] if not here else here[:1]  # typed into the box if its list has to be searched
    return fact.model_copy(update={"value": first})


def _decide_fact(f: FormField, c: Classification, profile: CandidateProfile, *, code_beside: bool = False,
                 job: JobContext = JobContext()) -> Decision:
    assert c.key is not None
    fact = _moving(f, profile) if c.key is FactKey.WILLING_TO_RELOCATE else _fact_for(c.key, profile)
    every = fact
    if fact is not None and c.key is FactKey.PREFERRED_LOCATIONS:
        fact = _best_places(fact, f, job)
        every = _best_places(fact.model_copy(update={"value": every.value}), FormField(**{**{k: getattr(f, k) for k in f.__slots__}, "role": "combobox", "options": ("",)}), job)
    if fact is None:
        status = profile.get(c.key)
        why = "no verified value" if status is None else f"value is {status.status.value}, not verified"
        return Decision(f, c, Outcome.NEEDS_USER, why)

    field_type = _MCP_FIELD_TYPE.get(f.role)
    if field_type is None:
        return Decision(f, c, Outcome.NEEDS_USER, f"unsupported control role {f.role!r}")

    if f.is_choice:
        option, why = match_option(fact, f.options, profile)
        if option is None and c.key is FactKey.WILLING_TO_RELOCATE and (here := [o for o in f.options if re.match(r"already\b", plain(o))]):
            city = profile.fillable(FactKey.CURRENT_CITY)
            option = here[0] if city and any(same_place(n, str(city.value)) for n in places_in(f.label)) else None
        if option is None:
            return Decision(f, c, Outcome.NEEDS_USER, why)
        value = option
    elif field_type == "checkbox":
        if not isinstance(fact.value, bool):
            return Decision(f, c, Outcome.NEEDS_USER, "checkbox needs a yes/no fact")
        value = "true" if fact.value else "false"
    else:
        text = _format_text(fact, f, profile)
        if text is None:
            return Decision(f, c, Outcome.NEEDS_USER, "value cannot be formatted for this field")
        if c.key is FactKey.PHONE and code_beside:
            text = national_number(text)
        if f.role == "spinbutton" and not re.fullmatch(r"-?\d+(\.\d+)?", text):
            return Decision(f, c, Outcome.NEEDS_USER, f"numeric field but value is {text!r}")
        value = text

    action = FillAction(f.ref, f.label, field_type, value, c.key, fact.source, choose=_chooser(every, profile))
    current = (f.value or f.display) if field_type != "checkbox" else ("true" if f.checked is True else "false")
    if _values_equal(current, value) or c.key is FactKey.CURRENT_CITY and current and pick_city(value, [current]):
        return Decision(f, c, Outcome.ALREADY_CORRECT, "field already holds the verified value", action)
    if why := _not_sure(c.key, fact, f, profile, job):
        return Decision(f, c, Outcome.NEEDS_APPROVAL, why, action)
    # Saved once is enough: also pay and work permission are filled in, and stand out on the review before anything is sent.
    return Decision(f, c, Outcome.FILL, f"verified {c.key.value} from {fact.source}", action)


def _chooser(fact: CandidateFact, profile: CandidateProfile) -> Callable[[tuple[str, ...]], str | None]:
    return lambda names: match_option(fact, names, profile)[0]


def _says(answer: str, f: FormField, c: Classification, source: str) -> Decision:
    """A yes or no worked out from what is known: as the form offers it, or in words."""
    if f.is_choice:
        option = same_stance(answer, real_options(f.options))
        if option is None:
            return Decision(f, c, Outcome.NEEDS_USER, "the form's choices don't include a plain answer")
        value = option
    else:
        value = answer
    current = f.value or f.display
    action = FillAction(f.ref, f.label, _MCP_FIELD_TYPE.get(f.role, "textbox"), value, None, source,
                        choose=lambda names: same_stance(answer, real_options(names)))
    if _values_equal(current, value):
        return Decision(f, c, Outcome.ALREADY_CORRECT, "already answered", action)
    return Decision(f, c, Outcome.FILL, source, action)


def _same_company(a: str, b: str) -> bool:
    small = {"inc", "ltd", "limited", "private", "pvt", "llc", "corp", "corporation", "technologies", "india", "the", "co", "company", "solutions"}
    x, y = ([w for w in plain(t).split() if w not in small] for t in (a, b))
    return bool(x) and bool(y) and (x == y or " ".join(x) in " ".join(y) or " ".join(y) in " ".join(x))


def _decide_from_job(f: FormField, c: Classification, profile: CandidateProfile, job: JobContext) -> Decision:
    """Questions that this job and the user's saved details answer together."""
    ask = Decision(f, c, Outcome.NEEDS_USER, c.reason)
    if f.role not in {"textbox", "combobox", "listbox", "searchbox"}:
        return ask
    city = profile.fillable(FactKey.CURRENT_CITY)
    match c.ask:
        case Ask.HEARD:
            if not job.found_by_app:
                return ask
            if f.is_choice:
                value = heard_option(f.options, job.company)
                if value is None:
                    return ask
            else:
                value = f"{job.company} careers page".strip() if job.company else "Your careers page"
            return Decision(f, c, Outcome.FILL, "found on the company's own job page", FillAction(
                f.ref, f.label, _MCP_FIELD_TYPE[f.role], value, None, "I found this job on the company's own page",
                choose=lambda names: heard_option(names, job.company)))
        case Ask.WORKED_HERE:
            if not job.employers or not job.company:
                return ask
            been = any(_same_company(job.company, e) for e in job.employers)
            return ask if been else _says("No", f, c, "not among the companies on your resume")
        case Ask.EMPLOYED:
            company = profile.fillable(FactKey.CURRENT_COMPANY)
            return _says("Yes", f, c, f"you work at {company.value}") if company else ask
        case Ask.BASED_IN:
            if city is None:
                return ask
            here = any(same_place(n, str(city.value)) for n in places_in(f.label))
            return _says("Yes" if here else "No", f, c, f"your city: {city.source}")
        case Ask.PLACE_OK:
            if not _known_place(places_in(f.label), profile):
                return ask
            return _says("Yes", f, c, "one of your cities")
        case Ask.WORK_COUNTRY:
            country = country_of(job.place)
            if country is None:
                return ask
            if f.is_choice:
                hits = [o for o in real_options(f.options) if plain(o) == plain(country)]
                if len(hits) != 1:
                    return ask
            return Decision(f, c, Outcome.FILL, "where this job is", FillAction(
                f.ref, f.label, _MCP_FIELD_TYPE[f.role], hits[0] if f.is_choice else country, None, "where this job is"))
        case Ask.PAY | Ask.PAY_NOTICE if f.role == "textbox":
            now, then = profile.fillable(FactKey.CURRENT_CTC), profile.fillable(
                FactKey.EXPECTED_CTC if c.ask is Ask.PAY else FactKey.NOTICE_PERIOD_DAYS)
            if now is None or then is None:
                return ask
            bare = FormField(**{**{k: getattr(f, k) for k in f.__slots__}, "label": "", "placeholder": None})
            first, second = _pay_text(now.value, bare), _pay_text(then.value, bare) if c.ask is Ask.PAY else f"{int(then.value)} days"
            value = f"Current {first}, expected {second}" if c.ask is Ask.PAY else f"Current pay {first}. Notice period {second}"
            return Decision(f, c, Outcome.FILL, "both from your saved answers", FillAction(f.ref, f.label, "textbox", value, None, now.source))
    return ask


def _decide_skill(f: FormField, c: Classification, profile: CandidateProfile) -> Decision:
    fact = profile.fillable(FactKey.SKILLS)
    skills = {normalize_label(s) for s in fact.value} if fact and isinstance(fact.value, list) else set()
    if normalize_label(f.label) not in skills:
        return Decision(f, c, Outcome.SKIPPED, "not a verified skill; left unchanged")
    if f.checked is True:
        return Decision(f, c, Outcome.ALREADY_CORRECT, "verified skill already checked")
    action = FillAction(f.ref, f.label, "checkbox", "true", FactKey.SKILLS, fact.source if fact else "")
    return Decision(f, c, Outcome.FILL, "verified skill", action)


def _decide_personal(f: FormField, c: Classification, profile: CandidateProfile) -> Decision:
    """Gender, ethnicity and the like: what the user saved, never worked out. Asked when nothing is saved."""
    if c.key is None or _fact_for(c.key, profile) is None or f.role not in {"combobox", "listbox", "textbox"}:
        return Decision(f, c, Outcome.USER_ONLY, c.reason)
    decision = _decide_fact(f, c, profile)
    return decision if decision.action else Decision(f, c, Outcome.USER_ONLY, decision.reason)


def _decide_radio_group(group: str, members: list[FormField], profile: CandidateProfile, job: JobContext = JobContext()) -> list[Decision]:
    """Radios are classified by their group label and answered by option label."""
    probe = FormField(ref=members[0].ref, role="combobox", label=group, value=None, placeholder=None,
                      checked=None, disabled=False, required=any(m.required for m in members), invalid=False,
                      options=tuple(m.label for m in members))
    c = classify(probe, company=job.company)
    decision = (_decide_fact(probe, c, profile, job=job) if c.kind is FieldKind.FACT else
                _decide_from_job(probe, c, profile, job) if c.kind is FieldKind.FROM_JOB else
                _decide_personal(probe, c, profile) if c.kind is FieldKind.PROTECTED_ATTRIBUTE else None)
    if decision is None:
        outcome = Outcome.USER_ONLY if c.kind in {FieldKind.DECLARATION, FieldKind.PROTECTED_ATTRIBUTE,
                                                  FieldKind.CREDENTIAL} else Outcome.NEEDS_USER
        return [Decision(m, c, outcome, f"radio group {group!r}: {c.reason}") for m in members]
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


# Facts that no form asks about someone else. Asked twice (once as text, once as a list), they mean the applicant twice.
ONLY_THE_APPLICANTS = frozenset({FactKey.CURRENT_CTC, FactKey.EXPECTED_CTC, FactKey.NOTICE_PERIOD_DAYS, FactKey.TOTAL_EXPERIENCE_YEARS,
                                 FactKey.PREFERRED_LOCATIONS, FactKey.WORK_AUTHORIZATION, FactKey.LINKEDIN_URL, FactKey.GITHUB_URL,
                                 FactKey.PORTFOLIO_URL})


def twins(fields: list[FormField]) -> dict[str, str]:
    """ref -> ref of an earlier box that asks for the same thing in the same way, so that the user answers once."""
    first: dict[tuple, str] = {}
    out: dict[str, str] = {}
    for f in fields:
        if f.role != "textbox" or f.disabled or classify(f).key not in ONLY_THE_APPLICANTS:
            continue
        key = (f.frame_url, normalize_label(f.label))
        if key in first:
            out[f.ref] = first[key]
        else:
            first[key] = f.ref
    return out


def build_plan(fields: list[FormField], profile: CandidateProfile, hints: dict[str, Hint] | None = None,
               job: JobContext = JobContext()) -> FillPlan:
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
        c = classify(f, company=job.company)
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
        if f.label and label_counts.get(normalize_label(f.label), 0) > 1 and c.kind is FieldKind.FACT and c.key not in ONLY_THE_APPLICANTS:
            # Two "Name" boxes (candidate and referee, say): we can't tell which is which.
            plan.decisions.append(Decision(f, c, Outcome.NEEDS_USER, "label appears on several fields; ambiguous"))
            continue
        if c.kind in {FieldKind.FACT, FieldKind.FROM_JOB, FieldKind.SKILL_TOGGLE} and (why := _foreign_section(f)):
            plan.decisions.append(Decision(f, c, Outcome.NEEDS_USER, why))
            continue
        match c.kind:
            case FieldKind.FACT:
                plan.decisions.append(_decide_fact(f, c, profile, code_beside=c.key is FactKey.PHONE and
                                                   dial_code_beside(f, fields), job=job))
            case FieldKind.FROM_JOB:
                plan.decisions.append(_decide_from_job(f, c, profile, job))
            case FieldKind.SKILL_TOGGLE:
                plan.decisions.append(_decide_skill(f, c, profile))
            case FieldKind.RESUME_UPLOAD:
                plan.decisions.append(Decision(f, c, Outcome.UPLOAD, "resume upload; chosen by the resume selector"))
            case FieldKind.FREE_TEXT_QUESTION:
                plan.decisions.append(Decision(f, c, Outcome.NEEDS_GENERATION, c.reason))
            case FieldKind.PROTECTED_ATTRIBUTE:
                plan.decisions.append(_decide_personal(f, c, profile))
            case FieldKind.CREDENTIAL | FieldKind.DECLARATION:
                plan.decisions.append(Decision(f, c, Outcome.USER_ONLY, c.reason))
            case _:
                plan.decisions.append(Decision(f, c, Outcome.NEEDS_USER, c.reason))

    for group, members in radio_groups.items():
        if why := _foreign_section(members[0]):
            c = Classification(FieldKind.UNKNOWN, reason=why)
            plan.decisions.extend(Decision(m, c, Outcome.NEEDS_USER, why) for m in members)
            continue
        plan.decisions.extend(_decide_radio_group(group, members, profile, job))
    return plan
