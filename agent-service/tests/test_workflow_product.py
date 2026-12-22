from pathlib import Path
"""The whole application journey on a synthetic page with every service wired:
PostgreSQL tracker and checkpoints, RAG, scripted Qwen, harness inventory,
resume upload, handoff learning and approval.
"""

import json
import time
import uuid

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.browser.gateway import BrowserGateway, GatewayConfig
from app.llm.client import ScriptedLlm
from app.rag.embed import HashingEmbedder
from app.rag.store import ingest_document
from app.storage import repository as repo
from app.workflow.application_graph import Services, build_application_graph
from tests.conftest import PG_DSN
from tests.docs_fixtures import RESUME_LINES, write_pdf
from tests.fakes import El, FakeMcp, FakePage

URL = "https://careers.acme.example/apply/42"
DECL = "I declare that the information provided is true and correct"
# Not a motivation or experience question, so this exercises the general path: retrieval,
# a free draft from the model and the grounding check (resume_answers.py handles the other two).
QUESTION = "What does reliable event processing mean to you?"


def page() -> FakePage:
    def on_submit(p):
        p.texts.append("Thank you for applying")

    return FakePage(url=URL, title="Apply", heading="Java Developer at Acme", elements=[
        El("textbox", "Full Name", "e5", required=True),
        El("textbox", "Email", "e7", required=True),
        El("textbox", "", "e30", required=True),                     # unlabelled; the inventory says type=tel
        El("textbox", "Contact handle", "e31", required=True),       # rules can't classify; the model can
        El("textbox", QUESTION, "e32", required=True),
        El("button", "Upload Resume", "e40"),
        El("checkbox", DECL, "e50", required=True),
        El("button", "Submit Application", "e60", on_click=on_submit),
    ], inventory=[
        {"tag": "input", "type": "text", "label": "Full Name", "role": "textbox"},
        {"tag": "input", "type": "email", "label": "Email", "role": "textbox"},
        {"tag": "input", "type": "tel", "label": "", "role": "textbox", "autocomplete": "tel"},
        {"tag": "input", "type": "text", "label": "Contact handle", "role": "textbox"},
        {"tag": "textarea", "type": "textarea", "label": QUESTION, "role": "textbox"},
        {"tag": "input", "type": "file", "label": "Upload Resume", "role": "button", "accept": ".pdf"},
        {"tag": "input", "type": "checkbox", "label": DECL, "role": "checkbox"},
    ])


def scripted_llm():
    claim = "I built a Payments Ledger service in Spring Boot with PostgreSQL and Kafka events."
    return ScriptedLlm({
        "classify_fields": [json.dumps({"fields": [{"ref": "e31", "meaning": "email", "confidence": 0.9}]})],
        "generate_answer": ["PLACEHOLDER"],
        "extract_procedure": [json.dumps({
            "name": "acme declaration", "purpose": "Tick the declaration box",
            "steps": [{"action": "check", "role": "checkbox", "label": DECL}], "expected_outcome": "box ticked"})],
    }), claim


@pytest.fixture
def setup(pg, tmp_path, profile):
    store = tmp_path / "docs"
    res = ingest_document(pg, write_pdf(tmp_path / "resume.pdf", RESUME_LINES), kind="resume", title="Backend resume",
                          store_root=store, embedder=HashingEmbedder())
    job_id = repo.upsert_job(pg, source="company_site", source_job_id=URL, url=URL, company="Acme",
                             title="Java Developer", location="Pune")
    stored = pg.execute("SELECT stored_path FROM documents WHERE id = %s", (res.document_id,)).fetchone()["stored_path"]
    return {"store": store, "job_id": job_id, "resume_id": res.document_id, "resume_path": stored}


async def make(pg, setup, profile, saver, llm, mcp=None):
    mcp = mcp or FakeMcp(FakePage(url="http://127.0.0.1/", title="", elements=[]), pages={URL: page()}, harness=True)
    gw = BrowserGateway(mcp, GatewayConfig(frozenset({"acme.example", "127.0.0.1"}), setup["store"],
                                           frozenset({".pdf"}), 5 * 1024 * 1024))
    await gw.connect()
    svc = Services(llm=llm, conn=pg, embedder=HashingEmbedder())
    return build_application_graph(gw, profile, saver, svc), mcp


def start_state(setup, task):
    return {"task_id": task, "url": URL, "job_id": setup["job_id"], "company": "Acme", "title": "Java Developer",
            "resume_document_id": setup["resume_id"], "resume_path": setup["resume_path"],
            "resume_label": "Backend resume v1"}


def cfg(task):
    return {"configurable": {"thread_id": task}, "recursion_limit": 60}


async def test_full_journey(pg, setup, profile):
    llm, claim = scripted_llm()
    llm.responses["generate_answer"] = [json.dumps({"answer": claim, "claims": [{"text": claim, "evidence_ids": []}]})]
    # Evidence ids are only known after ingestion; patch the scripted answer to cite the Kafka chunk.
    kafka_chunk = pg.execute("SELECT id FROM chunks WHERE text LIKE '%%Kafka events%%'").fetchone()["id"]
    llm.responses["generate_answer"] = [json.dumps({"answer": claim, "claims": [{"text": claim,
                                                                                  "evidence_ids": [kafka_chunk]}]})]
    task = uuid.uuid4().hex
    graph, mcp = await make(pg, setup, profile, InMemorySaver(), llm)
    result = await graph.ainvoke(start_state(setup, task), cfg(task))

    ask = result["__interrupt__"][0].value
    assert [q["label"] for q in ask["questions"]] == [QUESTION, DECL], ask["questions"]
    draft = ask["questions"][0]
    assert draft["outcome"] == "confirm_generated" and draft["proposed"] == claim         # a draft, not typed
    assert draft["claims"][0]["sources"][0]["citation"].startswith("Backend resume v1")  # sentence beside source
    p = mcp.page
    assert p.find("e30").value == "9000000001" or p.find("e30").value == "+91 90000 00001"  # inventory hint: tel
    assert p.find("e31").value == "candidate@example.com"                                  # model-mapped
    assert not p.find("e32").value                                                         # nothing typed yet
    sent = Path(mcp.last_upload[0])                                                        # right file, by id,
    assert sent.read_bytes() == Path(setup["resume_path"]).read_bytes()                   # under a human name
    assert sent.name == "Backend resume v1.pdf" and "outgoing" in sent.parts
    assert not p.find("e50").checked                                                       # declaration untouched

    # The user takes control, ticks the declaration, and hands back.
    t0 = int(time.time() * 1000)
    p.find("e50").checked = True
    p.recorded.append({"type": "check", "role": "checkbox", "label": DECL, "t": t0 + 5, "redacted": False})
    result = await graph.ainvoke(Command(resume={"answers": {"e32": claim}, "handoff": {  # user confirms the draft
        "started_ms": t0, "ended_ms": t0 + 10_000, "goal": "Tick the declaration"}}), cfg(task))
    ask = result["__interrupt__"][0].value
    assert ask["learned_skill"]["name"] == "acme_declaration" and ask["questions"] == []

    result = await graph.ainvoke(Command(resume={"answers": {}, "confirm_skill": True}), cfg(task))
    review = result["__interrupt__"][0].value
    assert review["kind"] == "approve_submit" and review["company"] == "Acme" and review["role"] == "Java Developer"
    assert review["resume"]["file"] == "Backend resume v1.pdf"  # what the employer sees
    assert p.find("e32").value == claim
    assert {u["label"] for u in review["uncertain"]} == {"Contact handle"}
    gen = next(g for k, g in review["generated"].items() if "reliable event processing" in k)  # keyed by field identity
    assert gen["evidence"][0]["citation"].startswith("Backend resume v1")

    result = await graph.ainvoke(Command(resume={"approve": True, "nonce": review["nonce"]}), cfg(task))
    assert result["status"] == "submitted"

    app = pg.execute("SELECT status, submitted_at, resume_document_id FROM applications WHERE task_id=%s",
                     (task,)).fetchone()
    assert app["status"] == "submitted" and app["submitted_at"] and app["resume_document_id"] == setup["resume_id"]
    answers = pg.execute("SELECT field_label, source FROM application_answers").fetchall()
    assert {a["source"] for a in answers} >= {"generated:confirmed", "user:synthetic-test"}
    skill = pg.execute("SELECT status FROM skills WHERE name = 'acme_declaration'").fetchone()
    assert skill["status"] == "validated"
    kinds = [e["kind"] for e in repo.events(pg, task)]
    assert "uploaded" in kinds[0:3] or "filled" in kinds and kinds[-1] == "submitted"
    assert len(llm.calls) == 3  # classify once, answer once, procedure once


async def test_duplicate_application_is_refused(pg, setup, profile):
    llm, _ = scripted_llm()
    graph, mcp = await make(pg, setup, profile, InMemorySaver(), llm)
    t1 = uuid.uuid4().hex
    await graph.ainvoke(start_state(setup, t1), cfg(t1))
    t2 = uuid.uuid4().hex
    second = await graph.ainvoke(start_state(setup, t2), cfg(t2))
    assert second["status"] == "duplicate"


async def test_restart_resumes_from_postgres_checkpoint(pg, setup, profile):
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    schema = pg.execute("SELECT current_schema() AS s").fetchone()["s"]
    dsn = f"{PG_DSN}?options=-csearch_path%3D{schema}"
    llm, claim = scripted_llm()
    llm.responses["generate_answer"] = [json.dumps({"answer": "", "claims": [], "insufficient_evidence": True})]
    task = uuid.uuid4().hex
    mcp = FakeMcp(FakePage(url="http://127.0.0.1/", title="", elements=[]), pages={URL: page()}, harness=True)
    async with AsyncPostgresSaver.from_conn_string(dsn) as saver:
        await saver.setup()
        graph, _ = await make(pg, setup, profile, saver, llm, mcp)
        first = await graph.ainvoke(start_state(setup, task), cfg(task))
        assert first["__interrupt__"][0].value["kind"] == "needs_input"
    navs = sum(1 for c in mcp.calls if c[0] == "browser_navigate")
    # "Process restart": a new saver, a new graph, same thread id.
    async with AsyncPostgresSaver.from_conn_string(dsn) as saver2:
        graph2, _ = await make(pg, setup, profile, saver2, llm, mcp)
        mcp.page.find("e50").checked = True
        resumed = await graph2.ainvoke(Command(resume={"answers": {"e32": "I have not used event-driven systems."}}),
                                       cfg(task))
        assert resumed["__interrupt__"][0].value["kind"] == "approve_submit"
    assert sum(1 for c in mcp.calls if c[0] == "browser_navigate") == navs
