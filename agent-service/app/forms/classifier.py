"""Deterministic form-field classification.

Precision over recall: a label that does not clearly match a known pattern is
classified UNKNOWN and goes to the user (or, later, to Qwen with the user
confirming). A wrong fill on a job application is far more expensive than one
extra question, so every pattern here is anchored and conservative.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from app.browser.snapshot import FormField
from app.profile.models import FactKey


class FieldKind(StrEnum):
    FACT = "fact"  # maps to one candidate fact
    SKILL_TOGGLE = "skill_toggle"  # checkbox labelled with a single skill
    RESUME_UPLOAD = "resume_upload"
    FREE_TEXT_QUESTION = "free_text_question"  # needs evidence-based generation + review
    CREDENTIAL = "credential"  # password, OTP, captcha: always the user's
    DECLARATION = "declaration"  # terms, consent, attestations: always the user's
    PROTECTED_ATTRIBUTE = "protected_attribute"  # gender, caste, disability...: always the user's
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Classification:
    kind: FieldKind
    key: FactKey | None = None
    reason: str = ""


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
    (FactKey.WORK_AUTHORIZATION, r"(work authori[sz]ation|are you (legally )?authori[sz]ed to work.*|visa status|do you require (visa )?sponsorship.*)"),
)

# "What is your notice period?" asks for the same thing as "Notice period".
_ASKED_AS_QUESTION = re.compile(r"^(?:what is|whats|what s|please (?:enter|provide|share|specify|mention)|enter|provide)(?: us)?(?: with)? your ")

# Searched anywhere in the label (re.search), because these phrases are
# often embedded in long sentences.
_CREDENTIAL = re.compile(r"\b(password|passcode|otp|one time (password|code)|verification code|captcha|pin(?! ?code))\b")
_DECLARATION = re.compile(
    r"\b(i agree|i accept|i consent|i declare|i certify|i confirm|i acknowledge|i understand|i have read|i have marked|i hereby|terms (and|&) conditions|"
    r"terms of (use|service)|privacy (policy|notice)|consent|do you agree|declaration|attest|true and correct)\b"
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
    r"^(why|what|how|describe|tell us|explain|briefly|share|summar)|\bcover letter\b|\b(motivation|about yourself)\b"
)


def classify(field: FormField, *, label_override: str | None = None) -> Classification:
    raw = label_override if label_override is not None else field.label
    label = normalize_label(raw or "")
    placeholder = normalize_label(field.placeholder or "")

    if not label and not placeholder:
        return Classification(FieldKind.UNKNOWN, reason="field has no accessible name or placeholder")

    text = label or placeholder
    # Safety classes are checked first and on both label and placeholder.
    for candidate in filter(None, (label, placeholder)):
        if _CREDENTIAL.search(candidate):
            return Classification(FieldKind.CREDENTIAL, reason="credential or verification field")
        if _DECLARATION.search(candidate):
            return Classification(FieldKind.DECLARATION, reason="declaration or consent")
        if _PROTECTED.search(candidate):
            return Classification(FieldKind.PROTECTED_ATTRIBUTE, reason="protected or sensitive personal attribute")

    if _RESUME.search(text) and field.role not in {"checkbox", "radio", "switch"}:
        if re.search(r"\b(upload|attach|choose)\b", text) or field.role == "button":
            return Classification(FieldKind.RESUME_UPLOAD, reason="resume upload control")

    for key, pattern in _FACT_PATTERNS:
        for candidate in filter(None, (label, placeholder if not label else "")):
            if re.fullmatch(pattern, candidate) or re.fullmatch(pattern, _ASKED_AS_QUESTION.sub("", candidate)):
                return Classification(FieldKind.FACT, key=key, reason=f"label matched {key.value}")

    if field.role in {"checkbox", "switch"} and 0 < len(text) <= 30 and len(text.split()) <= 3:
        return Classification(FieldKind.SKILL_TOGGLE, reason="short checkbox label, treated as a skill")

    if field.role in {"textbox"} and _FREE_TEXT.search(text) and not _PERSONAL_DETAIL.search(text):
        return Classification(FieldKind.FREE_TEXT_QUESTION, reason="open-ended question")

    return Classification(FieldKind.UNKNOWN, reason="no deterministic rule matched")
