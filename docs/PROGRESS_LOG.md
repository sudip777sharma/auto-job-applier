# Progress log

## 2026-12-22 (Claude, cloud session; branch `claude/deterministic-form-engine`)

Baseline: smoke scripts only, no tests.

Added: snapshot parser, candidate fact model, rule classifier, planner, verifier, browser gateway with policy, fastmcp client, form engine, LangGraph application workflow, PostgreSQL repository and migration, terminal runner, extended test page, deterministic-path benchmark, docs.

Measured (cloud VM, 4 vCPU Xeon 2.1 GHz):
- 114 tests: 111 pass, 3 integration tests deselected; PostgreSQL tests included via a local PostgreSQL 16.
- Parse + classify + plan for the 14-field test form: median 0.50 ms, p95 0.55 ms, 0 model calls.
- Batch fill on the fake MCP: 3 browser calls (snapshot, fill, verify snapshot).

Not measured: anything involving a real browser, Qwen3 4B or Mirage. The cloud network blocked browser downloads, the Ollama registry and Hugging Face.

Bugs found by tests and fixed: `-` stripped from experience ranges before parsing; an empty resume dict made LangGraph resume nothing; the review only listed the last round's fields.

## 2026-12-22, second session (cloud; same branch)

Built: product schema (migration 002), document ingestion and hybrid RAG, Qwen reasoning service with grounding check, matching and resume selection, discovery adapters and service, domain approvals, browser harness + console observer, skill registry and executor, Mirage observer, full workflow wiring (model hints, grounded answers, upload, handoff learning, tracker, Postgres checkpoints), FastAPI API, React UI, launcher, `start.bat`.

Measured in the cloud (4 vCPU Xeon, PostgreSQL 16 + pgvector 0.6):
- 172 tests: 169 pass, 3 live-service tests deselected.
- Retrieval over 320 chunks: keyword median 3.1 ms, hybrid with pgvector 4.0 ms (embedding time excluded).
- Full synthetic application journey: 3 model calls (field mapping, one answer, one procedure).

Not measured: Qwen and embedding latency, Mirage latency and accuracy, real browser timings, RAM. These need the laptop.

Bugs found and fixed: migration left an implicit transaction open and blocked the next ALTER TABLE; slotted dataclasses serialized with `__dict__`; magnitude suffixes ("1M") escaped the number check; a job URL with no listings stored nothing.

## 2026-12-22, third session: review gates (cloud; branch `fix/review-gates` from `617fc38`)

An independent review ran `617fc38` in real Chromium: 18 gate tests failed. Features frozen; only the gates.

Committed `docs/REVIEW_GATES.md` and both gate files unchanged (sha256 matches the upload). Before any code change: p5, p6 (2) and p7 failed exactly as the review says; the 15 browser gates could not connect because this machine has no Chromium.

Fixed, one commit per group: A (g8 ledger before the click, g4 digest-bound approval, g9 any submit-like click), B (g5 frame host, g6 sections, p5 Host/Origin/launch token, p6 whole-token numbers and content words), C (p1 model calls off the event loop, p2 MCP cwd = document store, p4 domain check before the tracker row, p7 structural challenge detection), D (g1 per-field isolation and custom dropdowns, g2 multi-step, g3/p3 required markers, full empty-field review, submit choice, file input by group, g7 answers by stable field identity), then the extras (readable upload name, MCP pinned to 0.0.88, fastmcp declared + cross-platform lock, server messages in errors, no Indeed Apply).

Results here: default suite 201 passed with PostgreSQL 16; gates p5, p6, p7 pass; the 15 browser gates are not run. Snapshot shapes for frames (`/baseURI`, `f1e2` refs), `[cursor=pointer]`, file inputs (role button, named by the label) and ref stability were read from Playwright 0.0.88's source, not observed.

## 2026-12-22, fourth session: Gate 0c (cloud; branch `fix/review-gates`)

The reviewer ran `da550a9` in real Chromium: all 19 earlier gates pass; round 3 found 11 failures, including a one-page form submitted ten times through "Continue". Committed `docs/REVIEW_GATES.md` (replaced) and `tests/test_review_gates_round3.py` unchanged (hashes match). Before any change: both r11 cases failed as described; the 11 browser gates could not connect (no Chromium).

Fixed in the review's order, r1 alone first: r1 (Next pressed only when the harness reports it can't submit; steps never pressed twice; stop on any submission), r11 (question not evidence, numbers with unit and subject, whole-word terms, every generated answer confirmed by the user), r10 (digest covers dropdown display values and attached files), r6 (headings naming another person), r5 (step in the field key; per-field memory keyed by field, not ref), r3 (empties and on-page values across steps), r7b (markers on ancestors' siblings; parser change landed in the r10 commit), r7 (displayed dropdown value answers the question), r8 (poll up to 3 s for options), r9 (submit of the filled form; landmarks excluded), then a UI follow-up for confirming drafts.

## 2026-12-22, fifth session: the one-screen flow in the product (cloud; branch `fix/review-gates` from `6edb66e`)

The reviewer ran `6edb66e` on the Windows laptop with Qwen3 4B, Mirage and PostgreSQL: all 32 gates pass. They wrote a layer around the product (`autopilot.py`, `autopilot.html`, `model_fixes.py`, `run_launcher.py`) and listed what to move into it.

No real browser here: Playwright's download is switched off in this container, and getting Chrome another way was refused, so every browser test is reported as not run.

Done, one commit per section: 1 (`type=button` whose script submits: the harness judges every click, hover and focus handler; 12 pages in jsdom; a real-browser test file), 2 (Home tab: one action from job link to review, asks only what's missing, drafts typed and editable on review, answers kept with the sensitive-fact rule, runs stored in PostgreSQL and recovered after a restart, practice job served by the launcher), 3 (required schemas, resume-line answers, page title, optional questions without a model call), 4 (selector event loop, MCP on 127.0.0.1 with a log, retries, UI rebuilt when sources change, embedding model offer), 5 (bold section lines, numbers tied to what was done, Mirage's `string`, fact shapes, notice period units, city aliases, late indexing, on-page list), 7 (`docs/PRODUCT_STATUS.md`).

