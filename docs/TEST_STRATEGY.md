# Test strategy

| Layer | Files | Needs |
| --- | --- | --- |
| Parser, classifier corpus, planner, verifier, policy | `test_snapshot`, `test_classifier`, `test_planner`, `test_policy` | nothing |
| Gateway + engine on a fake MCP | `test_gateway_engine` | nothing |
| Reasoning tasks with a scripted model, including adversarial invention attempts | `test_llm_tasks` | nothing |
| Matching and resume selection | `test_matching` | nothing |
| Harness script in jsdom, console parsing | `test_observer` | node + `npm install` in `browser-harness` |
| Inventory hints, upload detection, vision cross-check | `test_inventory_vision` | nothing |
| Storage, RAG, discovery, skills, full workflow journey, restart from Postgres checkpoint, API | `test_storage_pg`, `test_rag`, `test_discovery`, `test_skills`, `test_workflow_product`, `test_api` | `AJA_TEST_DATABASE_URL` (PostgreSQL 16, pgvector optional) |
| Fake-browser versions of the reviewer's gate findings | `test_review_fixes` | `AJA_TEST_DATABASE_URL` for p1 and p4 |
| Reviewer gates, real browser (owned by the reviewer, never edited here) | `test_review_gates`, `test_review_gates_product` (`-m integration`) | Playwright MCP 0.0.88 with real Chromium at `AJA_MCP_URL`, started by the launcher; PostgreSQL |
| Live services | `test_integration_live` (`-m integration`) | MCP, Ollama, Mirage on the laptop |

Synthetic candidate data only. No test touches a live job site or account.

## Commands

```
cd agent-service
python -m pytest                                   # everything except live services
python -m pytest -m integration                    # on the laptop
```

## Three kinds of evidence

Every result in this repository is one of these. Never report one as another.

| Kind | What it proves | Where |
| --- | --- | --- |
| **Fake** | Logic against `tests/fakes.py`, an in-memory MCP that prints Playwright MCP 0.0.88's text format. It runs no JavaScript and has no layout, so it can't prove that a real page renders the way the fake assumes. | default suite, `test_review_fixes` |
| **Local service** | A real program on this machine: PostgreSQL 16 + pgvector, Node (jsdom for the harness script), FastAPI's TestClient. | default suite with `AJA_TEST_DATABASE_URL` |
| **Real browser / real site** | Real Chromium through Playwright MCP 0.0.88 on local test pages (the reviewer's gates), or a live job site. | reviewer gates; nothing on a live site yet |

### Review gates, branch `fix/review-gates` (cloud session, 2026-12-22)

The cloud machine has no Chromium (Playwright's browser download is blocked and Ubuntu's `chromium` is a snap that can't run in the container), so the 15 browser gates could not run here. Each was fixed from the review's cause and direction and from Playwright 0.0.88's source, and covered by a fake-browser test. They must be run on the laptop before anyone calls them passing.

| Gate | Real browser | Fake / local version | Result here |
| --- | --- | --- | --- |
| control | not run | existing workflow tests | fake passes |
| g1 custom dropdown | not run | `test_g1_*` | fake passes |
| g2 multi-step | not run | `test_g2_*` | fake passes |
| g3 empty fields | not run | `test_g3_*` | fake passes |
| g4 page changed (2) | not run | `test_g4_*`, `test_approval_is_void_when_the_page_changed` | fake passes |
| g5 frame host | not run | `test_g5_*` | fake passes |
| g6 someone else's section | not run | `test_g6_*` | fake passes |
| g7 re-render | not run | `test_g7_*` | fake passes |
| g8 crash after click | not run | `test_g8_*`, `test_ledger_survives_a_new_gateway` | fake passes |
| g9 div submit | not run | `test_plain_click_refuses_a_div_that_submits` | fake passes |
| p1 slow model | not run | `test_p1_*` (event loop never stalls > 0.5 s) | fake + PostgreSQL pass |
| p2 upload root | not run | `test_p2_*` (launcher passes the store as MCP's cwd) | unit passes |
| p3 Greenhouse shape | not run | `test_p3_*` (with and without the harness) | fake passes |
| p4 domain retry | not run | `test_p4_*` | fake + PostgreSQL pass |
| p5 other websites | **passes** (no browser needed) | `test_api` token/origin tests | passes |
| p6 invented claims (2) | **passes** (no browser needed) | `test_llm_tasks` | passes |
| p7 Cloudflare in job text | **passes** (no browser needed) | `test_discovery` | passes |

Commands, from `agent-service`:

```
# default suite (fakes + local PostgreSQL)
AJA_TEST_DATABASE_URL=postgresql://... python -m pytest
# reviewer gates: start MCP with the launcher first (python -m app.launcher), then
AJA_TEST_DATABASE_URL=postgresql://... python -m pytest -m integration tests/test_review_gates.py tests/test_review_gates_product.py
```
