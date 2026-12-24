"""Candidate facts with provenance.

The core rule: the agent may only put a value into a form when that value is a
fact the user verified (or a preference the user stated). Anything inferred or
unknown stays out of the form and becomes a question for the user.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from enum import StrEnum
from typing import Iterable

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class FactKey(StrEnum):
    FULL_NAME = "full_name"
    FIRST_NAME = "first_name"
    LAST_NAME = "last_name"
    EMAIL = "email"
    PHONE = "phone"
    CURRENT_CITY = "current_city"
    PREFERRED_LOCATIONS = "preferred_locations"
    TOTAL_EXPERIENCE_YEARS = "total_experience_years"
    NOTICE_PERIOD_DAYS = "notice_period_days"
    CURRENT_COMPANY = "current_company"
    CURRENT_TITLE = "current_title"
    SKILLS = "skills"
    HIGHEST_QUALIFICATION = "highest_qualification"
    GRADUATION_YEAR = "graduation_year"
    LINKEDIN_URL = "linkedin_url"
    GITHUB_URL = "github_url"
    PORTFOLIO_URL = "portfolio_url"
    WILLING_TO_RELOCATE = "willing_to_relocate"
    COUNTRY = "country"
    STATE = "state"
    POSTAL_CODE = "postal_code"
    # What forms keep asking and only the user can say. Answered once, then used on every form.
    VISA_SPONSORSHIP = "visa_sponsorship"  # "Yes" or "No", for the country the user lives in
    OFFICE_WORK = "office_work"
    SERVING_NOTICE = "serving_notice"
    LAST_WORKING_DAY = "last_working_day"
    KNOWS_SOMEONE = "knows_someone_there"
    OVER_18 = "over_18"
    # Personal. Never worked out by the app and never given to the model: only what the user answered.
    GENDER = "gender"
    TRANSGENDER = "transgender"
    ETHNICITY = "ethnicity"
    HISPANIC_LATINO = "hispanic_or_latino"
    VETERAN = "veteran"
    DISABILITY = "disability"
    SEXUAL_ORIENTATION = "sexual_orientation"
    PRONOUNS = "pronouns"
    # Sensitive: filled from what the user saved, and pointed out at the review.
    CURRENT_CTC = "current_ctc"
    EXPECTED_CTC = "expected_ctc"
    DATE_OF_BIRTH = "date_of_birth"
    WORK_AUTHORIZATION = "work_authorization"
    POSTAL_ADDRESS = "postal_address"


SENSITIVE_KEYS = frozenset(
    {FactKey.CURRENT_CTC, FactKey.EXPECTED_CTC, FactKey.DATE_OF_BIRTH, FactKey.WORK_AUTHORIZATION, FactKey.POSTAL_ADDRESS}
)


PERSONAL_KEYS = frozenset({FactKey.GENDER, FactKey.TRANSGENDER, FactKey.ETHNICITY, FactKey.HISPANIC_LATINO, FactKey.VETERAN,
                           FactKey.DISABILITY, FactKey.SEXUAL_ORIENTATION, FactKey.PRONOUNS})


class FactStatus(StrEnum):
    VERIFIED = "verified"  # the user confirmed this value
    USER_PREFERENCE = "user_preference"  # the user stated it as a preference
    INFERRED = "inferred"  # derived by code or a model; never auto-filled
    UNKNOWN = "unknown"  # we know we don't know


FILLABLE_STATUSES = frozenset({FactStatus.VERIFIED, FactStatus.USER_PREFERENCE})

FactValue = str | int | float | bool | list[str]


_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
_PHONE = re.compile(r"^\+?[\d\s().-]{7,20}$")
_URL = re.compile(r"^https?://[^\s/]+\.[^\s]+$", re.I)
_BARE_HOST = re.compile(r"^(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:[/?#]\S*)?$", re.I)
_NUMERIC = {"total_experience_years": (0, 60), "notice_period_days": (0, 365), "graduation_year": (1950, 2100)}


_NO_NAMES = frozenset({"linkedin", "github", "none", "nil", "null", "yes", "not-applicable", "profile", "link", "url", "same", "nope", "resume"})
_PROFILE_PAGES = {"linkedin_url": "https://www.linkedin.com/in/", "github_url": "https://github.com/"}


def with_scheme(key: "FactKey", value: object) -> object:
    """``linkedin.com/in/name`` is a web address the user typed without ``https://``: add it.

    Only a bare host (with an optional path) gets the scheme; anything else is left for
    ``shape_problem`` to refuse, so "my linkedin" or "ftp://x" are still not web addresses.
    A LinkedIn or GitHub name typed by itself ("asha-rao") becomes the address of that profile.
    """
    if key.value.endswith("_url") and isinstance(value, str):
        text = value.strip()
        if (home := _PROFILE_PAGES.get(key.value)) and re.fullmatch(r"@?[A-Za-z0-9][A-Za-z0-9-]{1,98}[A-Za-z0-9]", text) and text.lower() not in _NO_NAMES:
            return home + text.lstrip("@")
        if text.startswith("//"):
            text = text[2:]
        if "://" not in text and _BARE_HOST.match(text):
            return "https://" + text
    return value


def shape_problem(key: "FactKey", value: object) -> str | None:
    """Why ``value`` can't be the user's ``key``, or None when it can."""
    k = key.value
    if k == "email" and not (isinstance(value, str) and _EMAIL.match(value.strip())):
        return "not an email address"
    if k == "phone" and not (isinstance(value, str) and _PHONE.match(value.strip())
                             and sum(ch.isdigit() for ch in value) >= 7):
        return "not a phone number"
    if k.endswith("_url") and not (isinstance(value, str) and _URL.match(value.strip())):
        return "not a web address (http or https)"
    if k in _NUMERIC:
        low, high = _NUMERIC[k]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            return f"not a number between {low} and {high}"
    return None


class CandidateFact(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: FactKey
    value: FactValue
    status: FactStatus
    source: str = Field(min_length=1, description="Where the value came from, e.g. 'user:onboarding' or 'resume:v3'")
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @field_validator("value")
    @classmethod
    def _not_blank(cls, value: FactValue) -> FactValue:
        if isinstance(value, str) and not value.strip():
            raise ValueError("fact value must not be blank")
        if isinstance(value, list) and not all(isinstance(v, str) and v.strip() for v in value):
            raise ValueError("list facts must contain non-blank strings")
        return value

    @model_validator(mode="before")
    @classmethod
    def _add_scheme(cls, data: object) -> object:
        if isinstance(data, dict) and "key" in data and "value" in data:
            try:
                key = FactKey(data["key"])
            except ValueError:
                return data
            return {**data, "value": with_scheme(key, data["value"])}
        return data

    @model_validator(mode="after")
    def _shape(self) -> "CandidateFact":
        """A value must look like what its key is: "not an email" is not an email."""
        if problem := shape_problem(self.key, self.value):
            raise ValueError(f"{self.key.value}: {problem}")
        return self

    @property
    def fillable(self) -> bool:
        return self.status in FILLABLE_STATUSES

    @property
    def sensitive(self) -> bool:
        return self.key in SENSITIVE_KEYS


class CandidateProfile(BaseModel):
    """The latest fact per key. Conflicting facts for one key are an error."""

    facts: dict[FactKey, CandidateFact] = Field(default_factory=dict)

    @classmethod
    def from_facts(cls, facts: Iterable[CandidateFact]) -> "CandidateProfile":
        by_key: dict[FactKey, CandidateFact] = {}
        for fact in facts:
            existing = by_key.get(fact.key)
            if existing is None or fact.updated_at > existing.updated_at:
                by_key[fact.key] = fact
        return cls(facts=by_key)

    def get(self, key: FactKey) -> CandidateFact | None:
        return self.facts.get(key)

    def fillable(self, key: FactKey) -> CandidateFact | None:
        fact = self.facts.get(key)
        return fact if fact is not None and fact.fillable else None

    def derived_name_parts(self) -> tuple[str, str] | None:
        """Split a verified full name only when it has exactly two words.

        Three-word names are ambiguous (middle name vs. two-word surname), so
        we refuse to guess and let the user answer once.
        """
        fact = self.fillable(FactKey.FULL_NAME)
        if fact is None or not isinstance(fact.value, str):
            return None
        parts = fact.value.split()
        return (parts[0], parts[1]) if len(parts) == 2 else None
