"""Deterministic form-field classification.

Precision over recall: a label that does not clearly match a known pattern is
classified UNKNOWN, compared with what the user answered before, and otherwise
asked. A wrong fill on a job application is far more expensive than one extra
question. The short labels every form has are matched whole, here; the questions
companies write in their own words are sorted by app/forms/topics.py.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from app.browser.snapshot import FormField
from app.discovery.facts import skills_in
from app.forms.topics import Ask, lists_genders, only_agrees, personal_topic, stance, subject, without_hints
from app.profile.models import FactKey


class FieldKind(StrEnum):
    FACT = "fact"  # maps to one candidate fact
    FROM_JOB = "from_job"  # follows from this job and what the user saved ("Have you worked here before?")
    SKILL_TOGGLE = "skill_toggle"  # checkbox labelled with a single skill
    RESUME_UPLOAD = "resume_upload"
    FREE_TEXT_QUESTION = "free_text_question"  # needs evidence-based generation + review
    CREDENTIAL = "credential"  # password, OTP, captcha: always the user's
    DECLARATION = "declaration"  # terms, consent, attestations: always the user's
    PROTECTED_ATTRIBUTE = "protected_attribute"  # gender, caste, disability...: only what the user said, never worked out
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Classification:
    kind: FieldKind
    key: FactKey | None = None
    reason: str = ""
    ask: Ask | None = None  # FROM_JOB: what is asked


def normalize_label(text: str) -> str:
    text = text.lower().replace("*", " ")
    text = re.sub(r"[^\w\s+#.]", " ", text)  # keep c++, c#, node.js
    text = re.sub(r"\s+", " ", text).strip()
    return text.rstrip(".").strip()


# Order matters: more specific patterns first. Every pattern is matched
# against the normalized label with re.fullmatch unless noted.
_FACT_PATTERNS: tuple[tuple[FactKey, str], ...] = (
    (FactKey.FIRST_NAME, r"(your )?(first|given) name"),
    (FactKey.LAST_NAME, r"(your )?(last|family) name|surname"),
    (FactKey.FULL_NAME, r"(your )?(full |candidate )?name|name as per (resume|records)"),
    (FactKey.EMAIL, r"(your |personal )?e ?mail( address| id)?|confirm (your )?e ?mail( address)?"),
    (FactKey.PHONE, r"(your )?(mobile|phone|contact|cell)( number| no)?|(mobile|phone) number with country code"),
    (FactKey.EXPECTED_CTC, r"expected (ctc|salary|compensation)( in lpa| \(lpa\)| lpa| per annum)?"),
    (FactKey.CURRENT_CTC, r"current (ctc|salary|compensation)( in lpa| \(lpa\)| lpa| per annum)?"),
    (FactKey.NOTICE_PERIOD_DAYS, r"(your )?notice period( (in|no\.? of|number of) (days|weeks|months)| days| weeks| months)?"),
    (
        FactKey.TOTAL_EXPERIENCE_YEARS,
        r"(total |overall )?(work |professional )?experience( in years| years)?|(total )?years of experience",
    ),
    (FactKey.PREFERRED_LOCATIONS, r"preferred (job |work )?locations?|location preference|(which|what) (location|city|office) are you applying (for|to)"),
    (FactKey.CURRENT_CITY, r"current (city|location)|city|location( city)?|(which|what) city do you (currently |now )?live in"),
    (FactKey.COUNTRY, r"(current )?country( of residence| region)?|country you (currently )?(live|reside) in|"
                      r"(which|what) country do you (currently )?(live|reside) in"),
    (FactKey.STATE, r"(current )?state( province| region)?|state of residence|province"),
    (FactKey.POSTAL_CODE, r"(postal|zip|pin) ?code|zip|pincode|zip postal code"),
    (FactKey.POSTAL_ADDRESS, r"(your )?((legal|current|permanent|mailing|postal|home|residential|street|full|complete) )*address"),
    (FactKey.CURRENT_COMPANY, r"current (company|employer|organi[sz]ation)"),
    (FactKey.CURRENT_TITLE, r"current (job )?(title|designation|role)"),
    (FactKey.HIGHEST_QUALIFICATION, r"highest (qualification|degree|education)"),
    (FactKey.GRADUATION_YEAR, r"(year of graduation|graduation year|passing year|year of passing)"),
    (FactKey.LINKEDIN_URL, r"linkedin( profile)?( url| link)?"),
    (FactKey.GITHUB_URL, r"github( profile)?( url| link)?"),
    (FactKey.PORTFOLIO_URL, r"(portfolio|personal website|website)( url| link)?"),
    (FactKey.WILLING_TO_RELOCATE, r"(are you )?willing to relocate"),
    (FactKey.DATE_OF_BIRTH, r"date of birth|dob|birth ?date"),
)

# "What is your notice period?" asks for the same thing as "Notice period".
_ASKED_AS_QUESTION = re.compile(r"^(?:what is|whats|what s|please (?:enter|provide|share|specify|mention)|enter|provide)(?: us)?(?: with)? your ")

# Searched anywhere in the label (re.search), because these phrases are
# often embedded in long sentences.
_CREDENTIAL = re.compile(r"\b(password|passcode|otp|one time (password|code)|verification code|captcha|pin(?! ?code))\b")
_DECLARATION = re.compile(
    r"\b(i agree|i accept|i consent|i declare|i certify|i confirm|i acknowledge|i understand|i have read|i have marked|i hereby|terms (and|&) conditions|"
    r"terms of (use|service)|privacy (policy|notice)|consent|do you agree|declaration|attest|true and correct|(?:indicate|confirm|show) your agreement|agreement by typing)\b"
)
_PROTECTED = re.compile(
    r"\b(gender|sex|caste|category \(sc|religion|ethnicity|race|disabilit|veteran|marital status|"
    r"sexual orientation|pronoun|nationality|criminal|convicted)"
)
_RESUME = re.compile(r"\b(resume|cv|curriculum vitae)\b")
# "What is your legal mailing address?" starts like an open question, but only the user knows the answer:
# no resume says it, and asking the model costs seconds for nothing.
_PERSONAL_DETAIL = re.compile(
    r"^(what|which) (is|are|was|were) your (?!.*\b(strength|weakness|goal|motivat|approach|experience|understanding|achievement|"
    r"accomplishment|philosophy|process|expectation|reason|interest|view|opinion|thought|contribution|role|plan|idea))"
)
_FREE_TEXT = re.compile(
    r"^(why|what|how(?! (?:many|much|long|soon|often)\b)|describe|tell us|explain|briefly|share|summar)|\bcover letter\b|\b(motivation|about yourself)\b|"
    r"^(?:(?:key|notable|biggest|major|your|top|academic|professional|achievements?|accomplishments?|and|or) )*(?:achievements?|accomplishments?)\b"
)


# Whole statements to agree with, offered as Yes and No: "I understand that Coinbase may use AI tools ...".
_STATEMENT = re.compile(r"^(?:by (?:submitting|clicking|checking|selecting)\b.*\b)?i (?:agree|accept|consent|acknowledge|understand|confirm|certify|have read|read and|hereby)\b")
# Rules for whole sentences are kept away from the text of a policy.
_LONGEST_QUESTION = 420


def classify(field: FormField, *, label_override: str | None = None, company: str = "") -> Classification:
    raw = label_override if label_override is not None else field.label
    label = normalize_label(raw or "")
    placeholder = normalize_label(field.placeholder or "")

    if not label and not placeholder:
        return Classification(FieldKind.UNKNOWN, reason="field has no accessible name or placeholder")

    text = label or placeholder
    # Safety classes are checked first and on both label and placeholder.
    if only_agrees(field.options):
        return Classification(FieldKind.DECLARATION, reason="the only choice is to agree")
    if lists_genders(field.options) and not re.search(r"\btransgender\b", label):
        return Classification(FieldKind.PROTECTED_ATTRIBUTE, key=FactKey.GENDER, reason="a personal question")
    for candidate in filter(None, (label, placeholder)):
        if _CREDENTIAL.search(candidate):
            return Classification(FieldKind.CREDENTIAL, reason="credential or verification field")
        if _DECLARATION.search(candidate):
            return Classification(FieldKind.DECLARATION, reason="declaration or consent")
        personal = personal_topic(raw if candidate is label and raw else candidate)
        # What a question explains in brackets isn't what it asks: Okta's "personal relationships" spell out "(including sexual ...)".
        asks = normalize_label(without_hints(raw)) if candidate is label and raw else candidate
        if personal or _PROTECTED.search(asks or candidate):
            return Classification(FieldKind.PROTECTED_ATTRIBUTE, key=personal, reason="a personal question")

    if _RESUME.search(text) and field.role not in {"checkbox", "radio", "switch"}:
        if re.search(r"\b(upload|attach|choose)\b", text) or field.role == "button":
            return Classification(FieldKind.RESUME_UPLOAD, reason="resume upload control")

    for key, pattern in _FACT_PATTERNS:
        for candidate in filter(None, (label, placeholder if not label else "")):
            if re.fullmatch(pattern, candidate) or re.fullmatch(pattern, _ASKED_AS_QUESTION.sub("", candidate)):
                return Classification(FieldKind.FACT, key=key, reason=f"label matched {key.value}")

    if field.role not in {"checkbox", "switch"} and len(text) <= _LONGEST_QUESTION:
        found = subject(raw or field.placeholder or "", company=company, techs=bool(skills_in(raw or "")))
        if isinstance(found, FactKey):
            return Classification(FieldKind.FACT, key=found, reason=f"asks for {found.value}")
        if found is not None:
            return Classification(FieldKind.FROM_JOB, ask=found, reason=f"asks for {found.value}")

    if field.role in {"checkbox", "switch"} and 0 < len(text) <= 30 and len(text.split()) <= 3:
        return Classification(FieldKind.SKILL_TOGGLE, reason="short checkbox label, treated as a skill")

    if field.role in {"textbox"} and _FREE_TEXT.search(text) and not _PERSONAL_DETAIL.search(text):
        return Classification(FieldKind.FREE_TEXT_QUESTION, reason="open-ended question")

    return Classification(FieldKind.UNKNOWN, reason="no deterministic rule matched")


def agreement(field: FormField) -> str | None:
    """What to choose, tick or press to agree with a declaration, or None when agreeing isn't one clear choice.

    Only for the user's own yes: the review shows the whole statement, and it goes on the form after they press send.
    """
    if field.role in {"checkbox", "switch"}:
        return "true"
    if field.role in {"combobox", "listbox"}:
        if one := only_agrees(field.options):
            return one
        says = {o: stance(o) for o in field.options if stance(o)}
        yes = [o for o, s in says.items() if s == "yes"]
        if len(yes) == 1 and _STATEMENT.search(normalize_label(field.label)):
            return yes[0]
    return None


_SIGNS = re.compile(r"\b(?:type|typing|enter|sign|signing|write|provide)\b.{0,40}\b(?:name|signature)\b|\be ?signature\b|\bsignature\b")


def signature(label: str, full_name: str | None, today: str) -> str | None:
    """What to type where a statement is agreed to by typing one's name: "Asha Rao", or "Asha Rao, 24 Dec 2026"."""
    text = normalize_label(label)
    if not full_name or not _SIGNS.search(text) or re.search(r"\binitials\b", text):
        return None
    return f"{full_name}, {today}" if re.search(r"\bdate\b", text) else full_name
