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
