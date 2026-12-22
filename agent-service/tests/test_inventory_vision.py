from pathlib import Path

from app.browser.observer import InventoryField
from app.browser.snapshot import FormField, parse_tool_response
from app.forms.inventory import hints_from_inventory, upload_controls
from app.profile.models import FactKey
from app.vision.observer import VisionService
from tests.fakes import El, FakePage


def inv(label="", type_="text", role="textbox", autocomplete="", name="", files=None):
    return InventoryField(tag="input", type=type_, id="", name=name, autocomplete=autocomplete, label=label, role=role,
                          required=False, disabled=False, files=files)


def ff(ref, label="", role="textbox"):
    return FormField(ref, role, label, None, None, None, False, False, False)


def test_unique_unlabelled_field_gets_autocomplete_hint():
    hints = hints_from_inventory([ff("e1", "Name"), ff("e2")], [inv("Name"), inv(type_="email")])
    assert hints == {"e2": FactKey.EMAIL}


def test_two_unlabelled_fields_are_not_guessed():
    assert hints_from_inventory([ff("e1"), ff("e2")], [inv(type_="email"), inv(type_="tel")]) == {}


def test_labelled_password_disguised_as_text_is_user_only():
    hints = hints_from_inventory([ff("e1", "Your code")], [inv("Your code", autocomplete="one-time-code")])
    assert hints == {"e1": "user_only"}


def test_upload_control_matched_by_name():
    page = FakePage(url="http://127.0.0.1/", title="t", elements=[El("button", "Upload Resume", "e9"),
                                                                   El("button", "Submit", "e10")])
    snap = parse_tool_response(page.render())
    ctrls = upload_controls(snap, [inv("Upload Resume", "file", "button", files=["x.pdf"])])
    assert [(c.ref, c.chosen) for c in ctrls] == [("e9", ("x.pdf",))]


def test_vision_reports_agreement_and_only_visual_text(tmp_path):
    page = FakePage(url="http://127.0.0.1/", title="t", elements=[El("textbox", "Email", "e2")])
    snap = parse_tool_response(page.render())
    fake = lambda p: {"text": [{"text": "Email", "score": 0.9, "bbox": [1, 2, 3, 4]},
                               {"text": "Date of joining", "score": 0.8}, {"text": "noise", "score": 0.1}]}
    report = VisionService(fake).observe(Path(tmp_path / "s.png"), snap)
    assert report.agreement == 0.5 and report.only_visual == ["Date of joining"]


def test_vision_failure_never_raises(tmp_path):
    def boom(p):
        raise RuntimeError("model missing")
    page = FakePage(url="http://127.0.0.1/", title="t", elements=[])
    r = VisionService(boom).observe(tmp_path / "s.png", parse_tool_response(page.render()))
    assert r.error and r.items == []
