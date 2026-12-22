import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.browser.observer import actions_between, parse_console

ROOT = Path(__file__).resolve().parent.parent
HARNESS = ROOT / "browser-harness"


def test_parse_console_lines():
    text = "\n".join([
        "Total messages: 3 (Errors: 0, Warnings: 0)", "",
        '[INFO] [AJA-FIELDS] {"path": "/a", "fields": [{"tag": "input", "type": "file", "label": "Resume", '
        '"role": "button", "files": ["abc.pdf"]}]} @ :1',
        '[INFO] [AJA-REC] {"type": "select", "role": "combobox", "label": "Notice", "value": "30 days", "t": 5} @ :1',
        '[INFO] [AJA-REC] {"type": "select", "role": "combobox", "label": "Security PIN", "value": "1234", "t": 6} @ :1',
        "[INFO] [AJA-REC] not json @ :1",
    ])
    ev = parse_console(text)
    assert ev.inventory[0].files == ("abc.pdf",)
    assert ev.actions[0]["value"] == "30 days"
    assert ev.actions[1]["redacted"] and ev.actions[1]["value"] == ""
    assert actions_between(ev, 6, 10) == [ev.actions[1]]


@pytest.mark.skipif(not shutil.which("node") or not (HARNESS / "node_modules" / "jsdom").exists(),
                    reason="needs node and `npm install` in browser-harness")
def test_harness_script_in_jsdom_records_no_secrets():
    out = subprocess.run(["node", str(HARNESS / "test" / "harness_check.cjs"),
                          str(ROOT / "test-pages" / "job-application.html"), str(HARNESS / "aja-harness.js")],
                         capture_output=True, text=True, timeout=60, check=True)
    lines = json.loads(out.stdout)
    assert not any("hunter2" in l or "Secret Name" in l for l in lines)
    ev = parse_console("\n".join(f"[INFO] {l} @ :1" for l in lines))
    labels = [f.label for f in ev.inventory]
    assert "Upload Resume" in labels and "Full Name" in labels
    kinds = [(a["type"], a["label"]) for a in ev.actions]
    assert ("select", "Preferred Location") in kinds and ("click", "Submit Application") in kinds
    assert all(a["redacted"] for a in ev.actions if a["type"] == "fill")


# Next round, section 1: the harness judges what a click on a type=button can run.
# jsdom runs the page's real scripts after the harness, as --init-script does, but it is
# not a browser. The same pages run in real Chromium in tests/test_browser_continue.py.
CONTINUE_PAGES = ROOT / "test-pages" / "continue"


@pytest.mark.skipif(not shutil.which("node") or not (HARNESS / "node_modules" / "jsdom").exists(),
                    reason="needs node and `npm install` in browser-harness")
@pytest.mark.parametrize("page, verdict", [
    ("listener_submit", "submits"),       # the reviewer's case: addEventListener -> form.submit()
    ("listener_fetch", "submits"),        # posts the form data with fetch
    ("delegated", "submits"),             # a document-level listener that checks the target
    ("hover_arms", "unknown"),            # the submitting handler is attached when the pointer arrives
    ("clicks_hidden_submit", "submits"),  # presses a hidden submit button
    ("bound_native", "unknown"),          # HTMLFormElement.prototype.submit.bind(form): native code
    ("obfuscated", "unknown"),            # f["sub"+"mit"]() behind two named functions
    ("added_late", "submits"),            # the listener arrives after the first report
    ("page_with_value", "unknown"),       # sends a typed value in the address
    ("safe_show", "safe"),
    ("safe_page", "safe"),
    ("inert", "none"),
])
def test_harness_judges_what_a_continue_click_can_run(page, verdict):
    out = subprocess.run(["node", str(HARNESS / "test" / "controls_check.cjs"), str(CONTINUE_PAGES / f"{page}.html"),
                          str(HARNESS / "aja-harness.js")], capture_output=True, text=True, timeout=60, check=True)
    controls = {c["label"]: c for c in json.loads(out.stdout)}
    assert controls["Continue"]["handlers"] == verdict
    report = '[INFO] [AJA-FIELDS] ' + json.dumps({"path": "/apply", "fields": [], "controls": list(controls.values())}) + " @ :1"
    assert parse_console(report).controls[0].cannot_submit is (verdict in {"none", "safe"})
