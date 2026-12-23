"""Section 3: how Qwen is used. Scripted model and PostgreSQL; the real Qwen numbers come from the laptop."""

from __future__ import annotations

import json

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.browser.gateway import BrowserGateway, GatewayConfig
from app.discovery.service import discover
from app.llm.client import OllamaLlm, ScriptedLlm, require_all
from app.llm.resume_answers import experience_answer, first_person, motivation_answer, question_kind, resume_lines
from app.llm.tasks import JobAnalysis, strip_company
from app.rag.embed import HashingEmbedder
from app.rag.store import ingest_document
from app.workflow.application_graph import Services, build_application_graph
from tests.docs_fixtures import RESUME_LINES, write_pdf
from tests.fakes import El, FakeMcp, FakePage

BULLETED = [
    "DEMO CANDIDATE", "EXPERIENCE", "Software Engineer, Example Telecom, 2024 - Present",
    "- Built REST APIs in Spring Boot for an order management system. Cut latency by half",
    "- Migrated four services from Java 8 to Java 17", "- responsible for on-call duties",
    "PROJECTS", "- Led a team of three students to ship a React app for mock interviews.",
    "SKILLS", "Java, Kafka",
]


@pytest.fixture
def resume(pg, tmp_path):
    def load(lines):
        ingest_document(pg, write_pdf(tmp_path / f"cv{len(lines)}.pdf", lines), kind="resume", title="Backend resume",
                        store_root=tmp_path / "docs", embedder=HashingEmbedder())
    return load


# --------------------------------------------------------------------------- schemas


def test_every_field_is_required_at_every_level():
    schema = require_all(JobAnalysis.model_json_schema())
    assert set(schema["required"]) == set(schema["properties"]) and "required_skills" in schema["required"]
    assert all("default" not in p for p in schema["properties"].values())

    class Inner(JobAnalysis):
        pass

    from pydantic import BaseModel

    class Outer(BaseModel):
        jobs: list[Inner] = []
        note: str = ""

    nested = require_all(Outer.model_json_schema())
    assert nested["required"] == ["jobs", "note"]
    assert set(nested["$defs"]["Inner"]["required"]) == set(nested["$defs"]["Inner"]["properties"])


def test_ollama_sends_the_required_schema_and_still_validates_defaults():
    sent = []

    def handler(request):
        body = json.loads(request.content)
        sent.append(body["format"])
        reply = {"title": "Java Developer", "company": "", "location": "", "employment_type": "unknown",
                 "work_mode": "unknown", "experience_min_years": None, "experience_max_years": None,
                 "required_skills": ["Java"], "preferred_skills": [], "responsibilities": []}
        return httpx.Response(200, json={"message": {"content": json.dumps(reply)}, "eval_count": 5})

    llm = OllamaLlm("http://ollama.test")
    llm._http = httpx.Client(transport=httpx.MockTransport(handler))
    out = llm.complete("analyze_job", "s", "u", JobAnalysis)
    assert out.required_skills == ["Java"] and "required_skills" in sent[0]["required"]


# --------------------------------------------------------------------------- which questions go where


@pytest.mark.parametrize("question, kind", [
    ("Why do you want to join us?", "motivation"),
    ("What interests you about this role?", "motivation"),
    ("Why are you interested in working at Northwind Labs?", "motivation"),
    ("Why are you leaving your current job?", None),              # not motivation: about leaving
    ("Why is there a gap in your employment?", None),
    ("Describe a REST API you built.", "experience"),
    ("Tell us about a project you are proud of.", "experience"),
    ("How many years of Kafka experience do you have?", None),    # wants a number: general path
    ("How did you hear about us?", None),
])
def test_question_kind(question, kind):
    assert question_kind(question) == kind


def test_resume_lines_from_bullets_keep_the_first_sentence_and_drop_duties(pg, resume):
    resume(BULLETED)
    texts = [x["text"] for x in resume_lines(pg)]
    assert "Built REST APIs in Spring Boot for an order management system" in texts   # "Cut latency" dropped
    assert "Migrated four services from Java 8 to Java 17" in texts                    # no full stop: kept whole
    assert not any("responsible" in t for t in texts)                                  # not something done
    assert any(t.startswith("Led a team") for t in texts)


def test_resume_lines_without_bullets_use_lines(pg, resume):
    resume(RESUME_LINES)
    texts = [x["text"] for x in resume_lines(pg)]
    assert texts[:2] == ["Built REST APIs in Spring Boot for an order management system",
                         "Migrated four services from Java 8 to Java 17 and fixed production defects"]


def test_experience_answer_is_the_resume_line_word_for_word(pg, resume):
    resume(RESUME_LINES)
    llm = ScriptedLlm({"pick_resume_lines": [json.dumps({"lines": [1]})]})
    out = experience_answer(llm, pg, "Describe a REST API you built.")
    assert out.status == "ok"
    assert out.answer == "I built REST APIs in Spring Boot for an order management system."
    assert out.claims[0]["sources"][0]["citation"].startswith("Backend resume v1")


def test_a_technology_the_resume_has_no_work_line_about_is_refused_without_asking_the_model(pg, resume):
    resume(RESUME_LINES)  # Kafka is only in the skills list and a project name line
    llm = ScriptedLlm({})
    out = experience_answer(llm, pg, "Describe your Kafka experience in production.")
    assert out.status == "needs_user" and "kafka" in out.problems[0] and not llm.calls


@pytest.mark.parametrize("picked", [[], [9], [0, -1]])
def test_no_fitting_line_means_no_answer(pg, resume, picked):
    resume(RESUME_LINES)
    llm = ScriptedLlm({"pick_resume_lines": [json.dumps({"lines": picked})]})
    assert experience_answer(llm, pg, "Describe a system you built.").status == "needs_user"


def test_motivation_answer_says_which_part_is_a_standard_opening(pg, resume):
    resume(RESUME_LINES)
    llm = ScriptedLlm({"pick_resume_lines": [json.dumps({"lines": [2, 2]})]})
    out = motivation_answer(llm, pg, "Why do you want to join us?", title="Backend Engineer", company="unknown",
                            job="Spring Boot services")
    assert out.answer.startswith("I'm applying for the Backend Engineer role because")   # no "at unknown"
    assert out.claims[0]["sources"][0]["citation"] == "Standard opening, not from your resume"
    assert [c["text"] for c in out.claims[1:]] == [
        "I migrated four services from Java 8 to Java 17 and fixed production defects."]  # a repeated pick counts once


def test_first_person_keeps_the_words():
    assert first_person("Built X; deployed Y") == "I built X and deployed Y."
    assert first_person("AWS migration led by me") == "I AWS migration led by me."  # caps kept, not rewritten


@pytest.mark.parametrize("title, company, out", [
    ("Backend Engineer (Java) \u2013 Northwind Labs", "Northwind Labs", "Backend Engineer (Java)"),
    ("SDE II | Acme", "Acme Corp", "SDE II"),
    ("Engineer - Payments", "Acme", "Engineer - Payments"),
    ("Java Developer", "unknown", "Java Developer"),
])
def test_strip_company(title, company, out):
    assert strip_company(title, company) == out


# --------------------------------------------------------------------------- page title, optional questions


async def test_the_page_title_reaches_the_job_analysis(pg, tmp_path):
    url = "https://careers.northwind.example/jobs/7"
    page = FakePage(url=url, title="Backend Engineer \u2013 Northwind Labs | Careers", heading="Backend Engineer",
                    texts=["Pune", "Build REST APIs in Java and Spring Boot for our payments platform. 2-4 years."],
                    elements=[El("button", "Apply", "e50")])
    mcp = FakeMcp(FakePage(url="http://127.0.0.1/", title="", elements=[]), pages={url: page})
    gw = BrowserGateway(mcp, GatewayConfig(frozenset({"northwind.example"}), tmp_path, frozenset({".pdf"}), 1024))
    await gw.connect()
    llm = ScriptedLlm({"analyze_job": [json.dumps({"title": "Backend Engineer \u2013 Northwind Labs",
                                                  "company": "Northwind Labs", "required_skills": ["Java"]})]})
    await discover(gw, pg, llm, url=url, open_top=0)
    assert not llm.prompts, "the page says enough, so the model isn't asked"
    row = pg.execute("SELECT analysis FROM job_analysis").fetchone()["analysis"]
    assert row["title"] == "Backend Engineer" and row["company"] == "Northwind Labs"


async def test_the_model_reads_a_page_the_rules_cannot(pg, tmp_path):
    url = "https://careers.northwind.example/jobs/8"
    page = FakePage(url=url, title="Backend Engineer \u2013 Northwind Labs | Careers", heading="Backend Engineer",
                    texts=["Pune", "You care about payments, you write things down and you like small careful teams."],
                    elements=[El("button", "Apply", "e50")])
    gw = BrowserGateway(FakeMcp(FakePage(url="http://127.0.0.1/", title="", elements=[]), pages={url: page}),
                        GatewayConfig(frozenset({"northwind.example"}), tmp_path, frozenset({".pdf"}), 1024))
    await gw.connect()
    llm = ScriptedLlm({"analyze_job": [json.dumps({"title": "Backend Engineer \u2013 Northwind Labs", "company": ""})]})
    await discover(gw, pg, llm, url=url, open_top=0)
    assert "Northwind Labs | Careers" in llm.prompts[0][1]
    row = pg.execute("SELECT analysis FROM job_analysis").fetchone()["analysis"]
    assert row["title"] == "Backend Engineer" and row["company"] == "Northwind Labs"


async def test_an_optional_question_no_document_answers_costs_no_model_call(pg, resume, profile, upload_root):
    resume(RESUME_LINES)
    url = "http://127.0.0.1:8765/apply"
    page = FakePage(url=url, title="t", heading="Apply", elements=[
        El("textbox", "Full Name", "e2", required=True), El("textbox", "How did you hear about us?", "e3"),
        El("textbox", "Anything else we should know?", "e4"), El("button", "Submit application", "e9")])
    gw = BrowserGateway(FakeMcp(page), GatewayConfig(frozenset({"127.0.0.1"}), upload_root, frozenset({".pdf"}), 10**6))
    await gw.connect()
    llm = ScriptedLlm({})
    graph = build_application_graph(gw, profile, InMemorySaver(), Services(llm=llm, conn=pg, embedder=HashingEmbedder()))
    result = await graph.ainvoke({"task_id": "t", "url": url}, {"configurable": {"thread_id": "t"}, "recursion_limit": 60})
    review = result["__interrupt__"][0].value
    assert review["kind"] == "approve_submit"
    assert not [c for c in llm.calls if c.task in {"generate_answer", "pick_resume_lines"}]
    assert {e["label"] for e in review["empty"]} >= {"How did you hear about us?", "Anything else we should know?"}


async def test_an_optional_question_with_an_approved_answer_is_still_filled(pg, resume, profile, upload_root):
    from app.profile.store import approve_answer

    approve_answer(pg, "How did you hear about us?", "From a friend.", [])
    url = "http://127.0.0.1:8765/apply"
    page = FakePage(url=url, title="t", heading="Apply", elements=[
        El("textbox", "Full Name", "e2", required=True), El("textbox", "How did you hear about us?", "e3"),
        El("button", "Submit application", "e9")])
    gw = BrowserGateway(FakeMcp(page), GatewayConfig(frozenset({"127.0.0.1"}), upload_root, frozenset({".pdf"}), 10**6))
    await gw.connect()
    graph = build_application_graph(gw, profile, InMemorySaver(), Services(llm=ScriptedLlm({}), conn=pg))
    await graph.ainvoke({"task_id": "t", "url": url}, {"configurable": {"thread_id": "t"}, "recursion_limit": 60})
    assert page.find("e3").value == "From a friend."
