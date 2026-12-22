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
| Reviewer gates, real browser (owned by the reviewer, never edited here) | `test_review_gates`, `test_review_gates_product`, `test_review_gates_round3` (`-m integration`) | Playwright MCP 0.0.88 with real Chromium at `AJA_MCP_URL`, started by the launcher; PostgreSQL |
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

### Gate 0c (round 3), branch `fix/review-gates` (cloud session, 2026-12-22)

Again no Chromium here. Each fix has at least two fake-browser variations the reviewer didn't list (`tests/test_review_fixes.py`, section "round 3").

| Gate | Real browser | Fake / local version | Result here |
| --- | --- | --- | --- |
| r1 Continue that submits | not run | submit-type Continue, `<input type=submit value=Next>`, inline `this.form.submit()`, unlisted button, no harness, Next that doesn't move, Next that submits anyway, user marks the control as submit | fake passes |
| r2 earlier values in review | not run | values from both steps with repeated refs | fake passes |
| r3 earlier empties disclosed | not run | optional empty on step 1; pre-filled value on step 1 | fake passes |
| r4 answer never moves question | not run | same ref on the next step, different question | fake passes |
| r5 same label, later step | not run | same label on the next step | fake passes |
| r6 heading-only section | not run | Emergency contact, References, applicant heading, job-title heading, later "About you" heading | fake passes |
| r7 dropdown set by the user | not run | user picks between rounds; three placeholder wordings | fake passes |
| r7b nested starred dropdown | not run | Greenhouse nesting, marker three levels up with "(required)", neighbour's star not borrowed, workflow asks | fake passes |
| r8 slow options | not run | menu after three polls, menu never loads, options without a match | fake passes |
| r9 footer field | not run | footer newsletter with an email box, feedback form below (no harness), two submits split by form | fake passes |
| r10 dropdown change after review | not run | dropdown changed, attached file changed, digest sensitivity | fake passes |
| r11 question isn't evidence (2) | **passes** (no browser needed) | substring tech, question-only skill, number words, unit mismatch, percentages, subject mismatch, confirm flow | passes |

## Next round (sections 1 to 5)

| Section | Real browser | Fakes, jsdom, PostgreSQL | Result here |
| --- | --- | --- | --- |
| 1 Continue whose script submits | `tests/test_browser_continue.py`: 9 submitting variants, 2 safe ones; **not run** | harness verdicts on 12 pages in jsdom; workflow on fakes for submits, unknown, old harness report, reset | jsdom and fakes pass |
| 2 One-screen flow | not run | `tests/test_autopilot.py`: whole run through the API, ask only what's missing, review edits, sensitive answers, restart at review and at a question, cut-off run, real sites scored only | passes |
| 3 Qwen use | not run (needs Qwen) | `tests/test_model_use.py`: required schema sent, question routing, resume lines with and without bullets, refusal without a model call, empty picks, page title, optional questions | passes |
| 4 Windows | not run on Windows | `tests/test_launcher_windows.py`: selector loop with `win32` patched in, MCP flags and log, restart on early exit, npm retries, UI rebuild, embedding offer | passes |
| 5 Defects | not run | `tests/test_defects.py`: each of the eight with variations | passes |

