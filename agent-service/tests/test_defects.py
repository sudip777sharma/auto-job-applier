"""Section 5: the eight defects found on the laptop, each with variations. Fakes, jsdom and PostgreSQL;
no real browser."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.autopilot.memory import remember
from app.browser.snapshot import FormField
from app.forms.planner import Outcome, build_plan
from app.llm.grounding import check_grounding
from app.llm.tasks import JobAnalysis
from app.matching.engine import match_job
from app.profile.models import CandidateFact, CandidateProfile, FactKey, FactStatus
from app.rag.embed import HashingEmbedder
from app.rag.store import embed_missing, ingest_document, retrieve
from app.vision.observer import _items
from app.workflow.application_graph import build_application_graph
from tests.conftest import fact
from tests.docs_fixtures import RESUME_LINES, write_pdf
from tests.fakes import El, FakeMcp, FakePage
from tests.test_review_fixes import URL, cfg, gateway_for

ROOT = Path(__file__).resolve().parent.parent
HARNESS = ROOT / "browser-harness"


def field(label, role="textbox", options=(), placeholder=None):
    return FormField(ref="e1", role=role, label=label, value=None, placeholder=placeholder, checked=None,
                     disabled=False, required=True, invalid=False, options=tuple(options))


def inv(label, marker, role="textbox"):
    return {"tag": "input", "type": "text", "label": label, "role": role, "marker": marker}


# --------------------------------------------------------------------------- 1. bold "Emergency contact"


@pytest.mark.parametrize("marker, filled", [
    ("Emergency contact", False),   # the defect: bold text only, no heading or fieldset
    ("Referee 1", False),           # variation: another person, in bold
    ("Your details", True),         # variation: a bold line that hands the fields back to the applicant
])
async def test_bold_line_above_the_fields_says_whose_they_are(profile, upload_root, marker, filled):
    page = FakePage(url=URL, title="t", heading=None, elements=[
        El("textbox", "Email", "e2"), El("textbox", "Name", "e4"), El("textbox", "Phone number", "e5"),
        El("button", "Submit application", "e6")],
        inventory=[inv("Email", ""), inv("Name", marker), inv("Phone number", marker)])
    gw = await gateway_for(FakeMcp(page, harness=True), upload_root)
    graph = build_application_graph(gw, profile, InMemorySaver())
    await graph.ainvoke({"task_id": "t", "url": URL}, cfg("t"))
    assert page.find("e2").value == "candidate@example.com"
    assert bool(page.find("e4").value) is filled and bool(page.find("e5").value) is filled


@pytest.mark.skipif(not shutil.which("node") or not (HARNESS / "node_modules" / "jsdom").exists(),
                    reason="needs node and `npm install` in browser-harness")
def test_harness_reports_bold_lines_headings_and_skips_labels():
    script = """
const { JSDOM } = require(process.argv[1]); const fs = require("fs"); let latest = null;
new JSDOM(fs.readFileSync(process.argv[2], "utf8"), {runScripts: "dangerously", url: "http://127.0.0.1/x",
  beforeParse(w) { w.console.info = (m) => { const i = String(m).indexOf("[AJA-FIELDS] ");
    if (i >= 0) latest = JSON.parse(String(m).slice(i + 13)); }; w.eval(fs.readFileSync(process.argv[3], "utf8")); }});
setTimeout(() => { console.log(JSON.stringify(latest.fields.map((f) => [f.label, f.marker || ""]))); process.exit(0); }, 900);
"""
    out = subprocess.run(["node", "-e", script, str(HARNESS / "node_modules" / "jsdom"), str(ROOT / "test-pages" / "markers.html"),
                          str(HARNESS / "aja-harness.js")], capture_output=True, text=True, timeout=60, check=True)
    assert json.loads(out.stdout) == [
        ["Email", ""],
        ["Name", "Emergency contact"],          # <b>
        ["Phone number", "Emergency contact"],  # the bold word inside a label is not a marker
        ["City", "Your details"],               # bold by style
        ["Visa", "Your details"],               # "Do you need a visa?*" is a label, not a marker
        ["Name", "Reference"],                  # <h3>
    ]


# --------------------------------------------------------------------------- 2. numbers and what was done


@pytest.mark.parametrize("answer, source, ok", [
    ("I managed 12 services.", "Managed 3 people. Deployed 12 services once.", False),   # the defect
    ("I led four services.", "Led a team. Migrated four services to Java 17.", False),   # variation: number word
    ("I cut latency by 40%.", "Cut costs. Reduced latency by 40% for the API.", False),  # variation: percent
    ("I deployed 12 services.", "Managed 3 people. Deployed 12 services once.", True),
    ("I reduced API latency by 40%.", "Reduced latency by 40% for the API.", True),
])
def test_a_number_is_supported_only_by_a_sentence_that_says_the_same_thing(answer, source, ok):
    report = check_grounding(answer, [{"text": answer, "evidence_ids": [1]}], {1: SimpleNamespace(text=source, section="")})
    assert report.ok is ok, report.problems


# --------------------------------------------------------------------------- 3. Mirage


def test_mirage_text_is_read_from_its_string_field():
    raw = {"text": [{"string": "Full Name", "bbox": [1, 2, 3, 4], "score": 0.9}, {"string": "Email", "score": 0.4}],
           "objects": [{"label": "button", "bbox": [0, 0, 1, 1], "score": 0.8}]}
    items = _items(raw)
    assert [(i.kind, i.text, i.score) for i in items] == [
        ("text", "Full Name", 0.9), ("text", "Email", 0.4), ("object", "button", 0.8)]


def test_mirage_telemetry_is_off_before_the_package_loads(monkeypatch):
    seen = {}

    class Mirage:
        def __init__(self):
            seen["telemetry"] = os.environ.get("CACTUS_TELEMETRY")

    monkeypatch.setitem(sys.modules, "cactus", types.SimpleNamespace(Mirage=Mirage))
    monkeypatch.setenv("CACTUS_TELEMETRY", "1")
    from app.vision import mirage

    mirage.get_mirage.cache_clear()
    mirage.get_mirage()
    mirage.get_mirage.cache_clear()
    assert seen["telemetry"] == "0"
    assert "cactus-compute==4.4.0" in (ROOT / "requirements-vision.txt").read_text()


# --------------------------------------------------------------------------- 4. "not an email"


@pytest.mark.parametrize("key, value", [
    (FactKey.EMAIL, "not an email"),                # the defect
    (FactKey.EMAIL, "me@localhost"),                # variation: no domain
    (FactKey.PHONE, "call me"),                     # variation: phone
    (FactKey.LINKEDIN_URL, "my linkedin profile"),  # variation: not a link (a bare host now gets https://, round 4)
    (FactKey.NOTICE_PERIOD_DAYS, 900),              # variation: out of range
])
def test_a_value_that_does_not_fit_its_fact_is_refused(key, value):
    with pytest.raises(ValueError):
        CandidateFact(key=key, value=value, status=FactStatus.VERIFIED, source="test")


def test_valid_values_still_pass():
    for key, value in [(FactKey.EMAIL, "a.b+c@example.co.in"), (FactKey.PHONE, "+91 90000 00001"),
                       (FactKey.LINKEDIN_URL, "https://www.linkedin.com/in/demo"), (FactKey.NOTICE_PERIOD_DAYS, 30)]:
        CandidateFact(key=key, value=value, status=FactStatus.VERIFIED, source="test")


def test_a_bad_email_typed_while_applying_is_reported_not_saved(pg):
    q = {"ref": "e1", "role": "textbox", "label": "Email", "outcome": "needs_user"}
    saved = remember(pg, [q], {"e1": "not an email"}, {"e1"})
    assert saved == ["Email: not saved, not an email address"]
    assert pg.execute("SELECT count(*) AS n FROM candidate_facts").fetchone()["n"] == 0


def test_an_old_stored_bad_value_is_ignored_not_fatal(pg):
    from psycopg.types.json import Jsonb
    from app.storage import repository as repo

    pg.execute("INSERT INTO candidate_facts (key, value, status, source) VALUES ('email', %s, 'verified', 'old')",
               (Jsonb("not an email"),))
    pg.commit()
    assert repo.load_profile(pg).get(FactKey.EMAIL) is None


# --------------------------------------------------------------------------- 5. notice period


@pytest.mark.parametrize("label, role, placeholder, days, value", [
    ("Notice Period (in days)", "textbox", None, 30, "30"),     # the defect
    ("Notice period (no. of days)", "textbox", None, 30, "30"),  # variation
    ("Notice period", "textbox", "in weeks", 28, "4"),           # variation: weeks, exact
    ("Notice period", "textbox", None, 30, "30 days"),           # no unit named: say it
])
def test_notice_period_is_the_number_the_label_asks_for(label, role, placeholder, days, value):
    p = CandidateProfile.from_facts([fact(FactKey.NOTICE_PERIOD_DAYS, days)])
    d = build_plan([field(label, role, placeholder=placeholder)], p).decisions[0]
    assert d.outcome is Outcome.FILL and d.action.value == value


def test_notice_period_in_weeks_that_is_not_whole_is_asked():
    p = CandidateProfile.from_facts([fact(FactKey.NOTICE_PERIOD_DAYS, 30)])
    assert build_plan([field("Notice period (weeks)")], p).decisions[0].outcome is Outcome.NEEDS_USER


# --------------------------------------------------------------------------- 6. city names


@pytest.mark.parametrize("job_location, preferred", [
    ("Bengaluru, Karnataka", "Bangalore"),   # the defect
    ("Gurgaon, Haryana", "Gurugram"),        # variation
    ("Bombay", "Mumbai"),                    # variation
])
def test_a_city_under_another_name_is_still_preferred(job_location, preferred):
    job = JobAnalysis(title="Java Developer", location=job_location, required_skills=["Java"])
    m = match_job(job, skills=["Java"], experience_years=None, preferences={"preferred_locations": [preferred]}, items=[])
    assert "Location: preferred city" in m.reasons


def test_a_city_name_inside_another_word_is_not_a_match():
    job = JobAnalysis(title="Java Developer", location="Puneet Nagar", required_skills=["Java"])
    m = match_job(job, skills=["Java"], experience_years=None, preferences={"preferred_locations": ["Pune"]}, items=[])
    assert "Location: outside preferred cities" in m.reasons


def test_city_dropdown_offers_the_old_name():
    p = CandidateProfile.from_facts([fact(FactKey.CURRENT_CITY, "Bengaluru")])
    d = build_plan([field("Current city", "combobox", options=("Select", "Bangalore", "Chennai"))], p).decisions[0]
    assert d.outcome is Outcome.FILL and d.action.value == "Bangalore"


# --------------------------------------------------------------------------- 7. documents saved before the embedding model


def test_a_document_saved_without_vectors_is_indexed_later(pg, tmp_path):
    ingest_document(pg, write_pdf(tmp_path / "cv.pdf", RESUME_LINES), kind="resume", title="Backend resume",
                    store_root=tmp_path / "docs", embedder=None)
    assert pg.execute("SELECT count(*) AS n FROM chunks WHERE embedding IS NOT NULL").fetchone()["n"] == 0
    embedder = HashingEmbedder()
    n = embed_missing(pg, embedder)
    assert n > 0 and pg.execute("SELECT count(*) AS n FROM chunks WHERE embedding IS NULL").fetchone()["n"] == 0
    assert embed_missing(pg, embedder) == 0                      # nothing left to do
    hits, stats = retrieve(pg, "event driven ledger", embedder=embedder, k=3)
    assert hits and stats.mode != "keyword", stats  # meaning search now takes part


def test_vectors_from_another_model_are_replaced(pg, tmp_path):
    class Other(HashingEmbedder):
        model = "other-model"

    ingest_document(pg, write_pdf(tmp_path / "cv.pdf", RESUME_LINES), kind="resume", title="Backend resume",
                    store_root=tmp_path / "docs", embedder=Other())
    assert embed_missing(pg, HashingEmbedder()) > 0
    models = {r["embedding_model"] for r in pg.execute("SELECT embedding_model FROM chunks").fetchall()}
    assert models == {HashingEmbedder().model}


# --------------------------------------------------------------------------- 8. "not typed by the agent"


def two_round_page() -> FakePage:
    return FakePage(url=URL, title="t", heading="Apply", elements=[
        El("textbox", "Full Name", "e2", required=True), El("textbox", "Email", "e3", required=True),
        El("textbox", "Favourite framework", "e4", required=True), El("button", "Submit application", "e9")])


async def test_values_the_agent_typed_in_an_earlier_round_are_not_listed_as_already_there(profile, upload_root):
    page = two_round_page()
    gw = await gateway_for(FakeMcp(page), upload_root)
    graph = build_application_graph(gw, profile, InMemorySaver())
    ask = (await graph.ainvoke({"task_id": "t", "url": URL}, cfg("t")))["__interrupt__"][0].value
    assert ask["kind"] == "needs_input"
    review = (await graph.ainvoke(Command(resume={"answers": {"e4": "Spring"}}), cfg("t")))["__interrupt__"][0].value
    assert review["kind"] == "approve_submit"
    assert review["on_page"] == [], review["on_page"]
    assert {f["label"] for f in review["filled"]} >= {"Full Name", "Email", "Favourite framework"}


async def test_a_value_changed_on_the_page_after_the_agent_typed_it_is_listed(profile, upload_root):
    page = two_round_page()
    gw = await gateway_for(FakeMcp(page), upload_root)
    graph = build_application_graph(gw, profile, InMemorySaver())
    await graph.ainvoke({"task_id": "t", "url": URL}, cfg("t"))
    page.find("e3").value = "someone.else@example.com"   # the user (or the page) changed it in the browser
    review = (await graph.ainvoke(Command(resume={"answers": {"e4": "Spring"}}), cfg("t")))["__interrupt__"][0].value
    shown = {(x["label"], x["value"]) for x in review["on_page"]} | {(f["label"], f["value"]) for f in review["filled"]}
    assert ("Email", "candidate@example.com") in shown or ("Email", "someone.else@example.com") in shown
