"""Run the application workflow against a real Playwright MCP server.

Uses a synthetic candidate by default, so it is safe on the local test page:

    python -m http.server 8765 --directory test-pages        (terminal 1)
    python -m app.run_form_fill --url http://127.0.0.1:8765/job-application.html

Questions and the submit approval are asked in this terminal. Answer a
question by typing a value, press Enter to skip it, or type "done" after you
have done the step yourself in the browser window.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.browser.gateway import BrowserGateway, GatewayConfig
from app.browser.mcp_client import connect
from app.config import get_settings
from app.profile.models import CandidateFact, CandidateProfile, FactKey, FactStatus
from app.workflow.application_graph import build_application_graph


def synthetic_profile() -> CandidateProfile:
    src = "synthetic:run_form_fill"
    v, p = FactStatus.VERIFIED, FactStatus.USER_PREFERENCE
    return CandidateProfile.from_facts([
        CandidateFact(key=FactKey.FULL_NAME, value="Demo Candidate", status=v, source=src),
        CandidateFact(key=FactKey.EMAIL, value="candidate@example.com", status=v, source=src),
        CandidateFact(key=FactKey.TOTAL_EXPERIENCE_YEARS, value=2, status=v, source=src),
        CandidateFact(key=FactKey.PREFERRED_LOCATIONS, value=["Pune"], status=p, source=src),
        CandidateFact(key=FactKey.SKILLS, value=["Java", "Spring Boot"], status=v, source=src),
        CandidateFact(key=FactKey.NOTICE_PERIOD_DAYS, value=60, status=v, source=src),
    ])


def ask_questions(payload: dict) -> dict:
    answers: dict[str, str] = {}
    print("\nThe agent needs you:")
    for q in payload["questions"]:
        hint = f" (proposed: {q['proposed']})" if q.get("proposed") else ""
        opts = f" options={q['options']}" if q.get("options") else ""
        print(f"- [{q['outcome']}] {q['label'] or q['ref']}{hint}{opts}: {q['reason']}")
        if q["outcome"] == "user_only":
            input("  Do this one yourself in the browser, then press Enter. ")
            continue
        value = input("  Your answer (Enter to skip): ").strip()
        if value:
            answers[q["ref"]] = value
    return {"answers": answers}


def ask_approval(payload: dict) -> dict:
    print("\nReady to submit on", payload.get("page_url"))
    for f in payload.get("filled", []):
        print(f"  {f['label']}: {f['value']}  ({f['source']})")
    typed = input(f"Type SUBMIT to click '{payload.get('submit_label')}', anything else cancels: ").strip()
    return {"approve": typed == "SUBMIT", "nonce": payload.get("nonce")}


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    args = parser.parse_args()

    s = get_settings()
    async with connect(s.mcp_url, s.tool_timeout_seconds) as client:
        gateway = BrowserGateway(client, GatewayConfig(s.allowed_hosts, s.upload_root, s.upload_extensions,
                                                       s.upload_max_bytes, s.tool_timeout_seconds))
        await gateway.connect()
        graph = build_application_graph(gateway, synthetic_profile(), InMemorySaver())
        config = {"configurable": {"thread_id": uuid.uuid4().hex}, "recursion_limit": 40}
        result = await graph.ainvoke({"task_id": config["configurable"]["thread_id"], "url": args.url}, config)
        while "__interrupt__" in result:
            payload = result["__interrupt__"][0].value
            reply = ask_questions(payload) if payload["kind"] == "needs_input" else ask_approval(payload)
            result = await graph.ainvoke(Command(resume=reply), config)

        print("\nFinal status:", result["status"])
        print(json.dumps([e for e in result.get("events", []) if e["kind"] == "filled"], indent=2))
        calls = gateway.metrics
        print(f"Browser calls: {len(calls)}, total {sum(c.seconds for c in calls):.2f}s")
        for c in calls:
            print(f"  {c.tool:<22} {c.seconds * 1000:7.1f} ms {'ok' if c.ok else 'FAILED'}")
    return 0 if result["status"] in {"submitted", "cancelled"} else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
