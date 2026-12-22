# Implementation plan

| Phase | Item | State |
| --- | --- | --- |
| 1 | Config (`app/config.py`), structured errors, pytest setup | built |
| 1 | Health checks for MCP / Ollama / Mirage | integration tests written, not run |
| 2 | Candidate facts with provenance and status | built |
| 2 | PostgreSQL schema, fact history, jobs, applications, audit | built, tested on PostgreSQL 16 |
| 2 | Preferences and resume metadata tables | planned |
| 3 | Snapshot parser for Playwright MCP format | built |
| 3 | Rule-based field classification | built (41-label corpus) |
| 3 | Planner: facts, options, ranges, radios, skills, sensitive approval | built |
| 3 | Batch fill + verify + one retry | built against fake MCP |
| 3 | File upload | gateway built; workflow blocked by known issue 2 |
| 3 | Unlabelled-field extraction | decision needed (known issue 2) |
| 4 | Qwen3 4B for unknown fields and open questions | planned |
| 4 | JD analysis, resume selection | planned |
| 5 | Handoff pause/resume | built (interrupts) |
| 5 | Demonstration capture and learned skills | planned; needs an observation channel |
| 6 | Postgres checkpointer, retries per error class, benchmarks on laptop | planned |
| 7 | FastAPI + React | not started |

## Next priorities

1. Run `pytest -m integration` and `python -m app.run_form_fill` on the laptop; fix whatever the real browser shows.
2. Decide known issue 2 (harness-only DOM extraction).
3. Wire the workflow to PostgreSQL (start_application, set_status, append_event) and the Postgres checkpointer.
4. Qwen3 4B for UNKNOWN fields, one batched JSON call per form, measured on the laptop.
