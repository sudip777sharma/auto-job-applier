# Progress log

> Kept as history, up to 23 December 2026. Where things stand now is in [PRODUCT_STATUS.md](PRODUCT_STATUS.md).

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


## 22 Dec 2026, round 4 (s1 to s5 and the small items)

No real browser here, same as before: every browser test is reported as not run.

Done, one commit each: the reviewer's `tests/test_review_gates_round4.py` committed unchanged (sha256 `ca2b2677...2a515`); s1 (`.gitignore` ignores resumes by document type only, `app/llm/resume_answers.py` committed, `scripts/fresh_clone_check.sh`); s2 (first Next on every site and step is a question, remembered per site and step; the harness only adds reasons to ask; in-page send barrier while an approved Next is pressed); s3 (resume attached again after a reopen or a lost file, review reads the page); s4 (number from the answer for a number box, refusals in plain words); s5 (only rounds in a row that change nothing count); small items (bare links get `https://`, the agent's window is named).

| Item | Real browser | Fakes, jsdom, PostgreSQL | Result here |
| --- | --- | --- | --- |
| s1 fresh clone | n/a | `scripts/fresh_clone_check.sh`: clone into an empty folder, install from the lock file, `npm ci`, default suite | passes; round 4 s1 gate passes |
| s2 Continue | round 4 s2 gate (12 pages), `test_browser_continue.py`: **not run** | barrier on 7 sending pages and 1 read-only page in jsdom; graph on fakes: first-time ask, remembered approval, harness can only block, barrier armed before the click and off before the approved submit, blocked send told and forgotten | passes |
| s3 resume after restart | round 4 s3 gate: **not run** | `tests/test_round4_fixes.py` s3 (3 tests) | passes |
| s4 "60 days" | round 4 s4 gate: **not run** | s4 (7 tests: four answer shapes, two unreadable answers, plain refusal text) | passes |
| s5 stuck | round 4 s5 gate: **not run** | s5 (3 tests: edits and a restart, a round that changes nothing, new answers each time); the first and third fail on the old code | passes |
| Small items | not run | bare links (5 shapes, 4 refusals, other facts untouched), agent window wording | passes |

## 23 Dec 2026, round 5 (one fix first, then the island and learning)

No real browser and no real window here: everything below ran on the stand-in browser, jsdom, recorders in place of Windows' window calls, a scripted model and PostgreSQL 16.

| Part | Pushed | Real browser or window | Stand-ins | Result here |
| --- | --- | --- | --- | --- |
| 1 Barrier keys (ScrollLock, Pause), strict stand-in keys, four Continue tests, a next page that didn't load, the reviewer's round 3 diff | `1481172`, alone | reviewer's run with the same keys: 10 of 10 round 4 gates; **not run here** | `tests/test_round5_fixes.py` (27) | 416 passed; fresh clone the same |
| 2 Floating island, take control and resume while waiting, agent browser to the front, practice job under Details | `17d358e` | **not run** (no display; not on Windows) | `tests/test_island.py` (18), `ui/test/island_check.mjs` (29 checks) | 434 passed; fresh clone the same |
| 3 Take control at any time, learn (Keep or Forget), reuse after two good runs, carry on from the page | this push | **not run** | `tests/test_take_control.py` (34), island checks (41 in all) | see the report |
