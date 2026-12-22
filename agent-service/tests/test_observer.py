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
