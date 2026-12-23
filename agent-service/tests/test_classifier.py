import pytest

from app.browser.snapshot import FormField
from app.forms.classifier import FieldKind, classify
from app.profile.models import FactKey


def field(label: str, role: str = "textbox", placeholder: str | None = None) -> FormField:
    return FormField(ref="e1", role=role, label=label, value=None, placeholder=placeholder, checked=None,
                     disabled=False, required=False, invalid=False)


# A labelled corpus. Each row is (label, role, expected kind, expected key).
CORPUS = [
    ("Full Name", "textbox", FieldKind.FACT, FactKey.FULL_NAME),
    ("Name*", "textbox", FieldKind.FACT, FactKey.FULL_NAME),
    ("First Name", "textbox", FieldKind.FACT, FactKey.FIRST_NAME),
    ("Last name", "textbox", FieldKind.FACT, FactKey.LAST_NAME),
    ("Surname", "textbox", FieldKind.FACT, FactKey.LAST_NAME),
    ("Email", "textbox", FieldKind.FACT, FactKey.EMAIL),
    ("E-mail Address", "textbox", FieldKind.FACT, FactKey.EMAIL),
    ("Email ID", "textbox", FieldKind.FACT, FactKey.EMAIL),
    ("Confirm Email", "textbox", FieldKind.FACT, FactKey.EMAIL),
    ("Mobile Number", "textbox", FieldKind.FACT, FactKey.PHONE),
    ("Phone", "textbox", FieldKind.FACT, FactKey.PHONE),
    ("Contact No.", "textbox", FieldKind.FACT, FactKey.PHONE),
    ("Years of Experience", "spinbutton", FieldKind.FACT, FactKey.TOTAL_EXPERIENCE_YEARS),
    ("Total Experience (Years)", "combobox", FieldKind.FACT, FactKey.TOTAL_EXPERIENCE_YEARS),
    ("Notice Period", "textbox", FieldKind.FACT, FactKey.NOTICE_PERIOD_DAYS),
    ("Notice period (in days)", "spinbutton", FieldKind.FACT, FactKey.NOTICE_PERIOD_DAYS),
    ("Expected CTC (LPA)", "textbox", FieldKind.FACT, FactKey.EXPECTED_CTC),
    ("Current CTC", "textbox", FieldKind.FACT, FactKey.CURRENT_CTC),
    ("Preferred Location", "combobox", FieldKind.FACT, FactKey.PREFERRED_LOCATIONS),
    ("Current Location", "textbox", FieldKind.FACT, FactKey.CURRENT_CITY),
    ("LinkedIn Profile URL", "textbox", FieldKind.FACT, FactKey.LINKEDIN_URL),
    ("GitHub", "textbox", FieldKind.FACT, FactKey.GITHUB_URL),
    ("Are you willing to relocate?", "combobox", FieldKind.FACT, FactKey.WILLING_TO_RELOCATE),
    ("Date of Birth", "textbox", FieldKind.FACT, FactKey.DATE_OF_BIRTH),
    ("Java", "checkbox", FieldKind.SKILL_TOGGLE, None),
    ("Spring Boot", "checkbox", FieldKind.SKILL_TOGGLE, None),
    ("Why are you interested?", "textbox", FieldKind.FREE_TEXT_QUESTION, None),
    ("Cover letter", "textbox", FieldKind.FREE_TEXT_QUESTION, None),
    ("Password", "textbox", FieldKind.CREDENTIAL, None),
    ("Enter OTP", "textbox", FieldKind.CREDENTIAL, None),
    ("I agree to the Terms and Conditions", "checkbox", FieldKind.DECLARATION, None),
    ("I declare that the information provided is true and correct", "checkbox", FieldKind.DECLARATION, None),
    ("I consent to the processing of my data", "checkbox", FieldKind.DECLARATION, None),
    ("Gender", "combobox", FieldKind.PROTECTED_ATTRIBUTE, FactKey.GENDER),
    ("Do you have a disability?", "combobox", FieldKind.PROTECTED_ATTRIBUTE, FactKey.DISABILITY),
    ("Upload Resume", "button", FieldKind.RESUME_UPLOAD, None),
    # Must NOT be mistaken for a known fact:
    ("Years of experience with Kafka", "spinbutton", FieldKind.UNKNOWN, None),
    ("Company name", "textbox", FieldKind.UNKNOWN, None),
    ("Referee name", "textbox", FieldKind.UNKNOWN, None),
    ("Referee email", "textbox", FieldKind.UNKNOWN, None),
    ("", "textbox", FieldKind.UNKNOWN, None),
]


@pytest.mark.parametrize("label,role,kind,key", CORPUS)
def test_corpus(label, role, kind, key):
    c = classify(field(label, role))
    assert (c.kind, c.key) == (kind, key), c.reason


def test_corpus_accuracy_meets_target():
    # The product target is >= 99% on known fields. Report the measured number.
    hits = sum(classify(field(l, r)).kind == k and classify(field(l, r)).key == key for l, r, k, key in CORPUS)
    assert hits / len(CORPUS) >= 0.99


def test_placeholder_used_when_label_missing():
    c = classify(field("", placeholder="Email address"))
    assert c.key is FactKey.EMAIL


def test_credential_in_placeholder_wins():
    assert classify(field("Code", placeholder="Enter the OTP")).kind is FieldKind.CREDENTIAL
