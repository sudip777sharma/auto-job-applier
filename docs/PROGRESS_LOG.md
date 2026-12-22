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
