# Architecture

Status markers: **[built]** implemented and unit-tested, **[partial]**, **[planned]**.

```
            user (terminal now, FastAPI/React later)
                 |  interrupts: needs_input / approve_submit
                 v
   LangGraph application workflow  [built]   app/workflow/application_graph.py
     open_page -> fill_known -> route -> ask_user -> apply_answers -> fill_known ...
                                     \-> prepare_review -> review -> submit | cancelled
                 |
     +-----------+-------------+------------------+
     |                         |                  |
 form engine [built]     candidate profile [built]   storage [built]
 snapshot parser          facts + provenance          PostgreSQL, plain SQL
 classifier (rules)       verified / preference /     facts history, jobs,
 planner, verifier        inferred / unknown          applications, audit log
     |
 BrowserGateway [built]  app/browser/gateway.py
   tool allowlist, host allowlist, upload path policy,
   single-use submit approval, per-call latency metrics
     |
 Playwright MCP (fastmcp client)  [built, verified for schema only]
     |
 dedicated browser profile on the user's machine

 Qwen3 4B via Ollama  [planned]  only for UNKNOWN fields and open questions
 Mirage               [planned]  only as visual evidence when the snapshot is insufficient
```

## Key rules (enforced in code, not prompts)

- **The model never drives the browser.** `MODEL_TOOLS` is snapshot and screenshot only. Everything that changes a page goes planner -> gateway.
- **Allowlist, not denylist.** Tools the server adds later are not exposed. `browser_evaluate`, `browser_run_code`, `browser_run_code_unsafe` are additionally forbidden by name.
- **Verified facts only.** `FactStatus.INFERRED` and `UNKNOWN` are never filled. Sensitive keys need per-application approval even when verified.
- **Every fill is verified by a fresh snapshot.** `browser_fill_form` stops at the first failing field, and sites rewrite values (phone masks), so the tool's success is not evidence.
- **Submission needs a nonce.** The review interrupt carries a nonce; only a resume with that nonce submits, once.
- **Interrupt-only nodes.** LangGraph re-runs a node from its start on resume; `ask_user` and `review` contain nothing but `interrupt()`.
- **Dedup in the database.** A partial unique index allows one live or submitted application per job; a canonical company/title/location key catches the same role on two sites.

## Data flow for one form

1. `snapshot` -> `parse_tool_response` -> `FormField` list (ref, role, label, value, options, required, group).
2. `classify` each field (rules only) -> `FieldKind` + `FactKey`.
3. `build_plan` -> per field: fill / already correct / needs approval / needs user / user only / needs generation / skip.
4. `fill_fields` -> one `browser_fill_form` call for the whole batch.
5. `snapshot` again -> `verify_fill` -> mismatches retried once, then asked.

## Known limits of the accessibility snapshot

The snapshot gives role, accessible name, value, placeholder and states. It does **not** give input type, `name`, `id`, `autocomplete`, and it shows a file input as a plain button. Unlabelled fields are therefore UNKNOWN, and resume upload is not yet wired in. See `KNOWN_ISSUES.md`.
