# Implementation plan and status

> Kept as history: the first plan, from 22 December 2026. How it is built now is in [ARCHITECTURE.md](ARCHITECTURE.md).

Legend: **built** = implemented and covered by automated tests in the cloud; **built, unverified live** = same, but depends on a local service or real site not available in the cloud; **partial**; **not started**.

| # | Milestone | State |
| --- | --- | --- |
| 1 | Audit and stabilize | built (migration lock leak and other bugs fixed, see PROGRESS_LOG) |
| 2 | Candidate profile: facts with status/source/confidence, experience/projects/education/certifications, preferences, approved answers | built |
| 2 | Document ingestion: PDF/DOCX/TXT/MD, sections, chunks, versions, read-only originals | built |
| 3 | Hybrid retrieval: Postgres full-text + pgvector (or Python cosine fallback), reciprocal rank fusion, citations | built |
| 3 | Evidence-grounded answers with a code-level grounding check | built; adversarial tests pass with a scripted model |
| 4 | Qwen3 4B via Ollama: job analysis, unknown fields (batched), answers, procedure extraction | built, unverified live |
| 4 | Mirage: screenshot evidence for unlabelled fields, compared with the snapshot | built, unverified live (output format read defensively) |
| 5 | Discovery: Naukri/Indeed/generic adapters, single job URLs, blockers, pacing, dedup | built, unverified live |
| 5 | Matching: explained score, required vs preferred, missing skills, relevant projects | built |
| 6 | Resume selection by content; upload with post-upload check | built, unverified live |
| 6 | Tailored resume generation | not started (selection only) |
| 6 | Multi-select, date pickers, custom widgets | partial (handoff + learned skills) |
| 7 | Harness: field inventory, redacted action recording, on-page indicator | built (script tested in jsdom) |
| 7 | Skill learning: draft from demonstration, confirm, dry-run validation, trust after 2 runs | built; automatic replay of trusted skills inside the workflow is not wired yet |
| 8 | Postgres persistence and restart-safe LangGraph checkpoints | built (restart test passes) |
| 9 | Domain approvals | built |
| 10 | FastAPI + React UI | built (UI typechecks and builds; not exercised in a real browser) |
| 11 | Regression / safety tests | 172 tests (169 run in the cloud), see TEST_STRATEGY |
| 12 | One-command start: `start.bat` / `python -m app.launcher` | built, unverified on Windows |

## Review gates first

`docs/REVIEW_GATES.md` (reviewer-owned) overrides the order above: features are frozen until both gate files pass in a real browser. Branch `fix/review-gates` holds the fixes; see TEST_STRATEGY for what has and hasn't run. Indeed Apply is removed from the plan (terms A.3.5); Indeed discovery remains.

## Next priorities

1. Run both review gate files on the laptop in real Chromium (MCP started by the launcher); fix what fails.
2. Then Gate 1 of REVIEW_GATES.md: one real Greenhouse form, filled and not submitted.
3. Replay trusted skills automatically when the same blocker appears (after the gates).
3. Tailored resume as a separate DOCX built only from existing resume sentences.
4. Multi-page form navigation ("Next" buttons) as an explicit, verified step.
