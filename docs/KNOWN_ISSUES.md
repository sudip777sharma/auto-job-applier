# Known issues

1. **Not yet run in a real browser.** All browser tests use `tests/fakes.py`, which emits Playwright MCP 0.0.88's snapshot format. The gateway's schema detection was checked against a live 0.0.88 server, but the cloud machine used on 2026-12-22 could not download a browser. Run `pytest -m integration` on the dev laptop.
2. **Unlabelled fields and file inputs are invisible to the planner.** The accessibility snapshot has no input type, `name`, `id` or `autocomplete`, and shows a file input as a button. Option to decide: a fixed, read-only DOM extraction script run by the harness (never written by the model), which means allowing `browser_evaluate` for the harness only, pinned by hash.
3. **Resume upload is not wired into the workflow.** `BrowserGateway.upload` (click + `browser_file_upload` + path policy) exists and is tested; detection of the upload control depends on issue 2.
4. **Qwen3 4B is not integrated.** UNKNOWN fields and open questions (`NEEDS_GENERATION`) go to the user. Plan: `think: false`, `format: json`, `keep_alive` to avoid reloads, one batched call per form, output validated against an enum.
5. **Mirage is not integrated.** Its output schema has not been inspected in this repo. The PyPI package named `cactus` is an unrelated static-site generator; install Mirage from Cactus Compute's instructions.
6. **Procedural learning (handoff demonstrations) has no observation channel.** Playwright MCP exposes no tool that reports what a human did in the page. Recording needs an injected listener (an init script) owned by the harness. Until then, handoff is pause and resume only.
7. **Checkpoints are in memory.** `InMemorySaver` survives a new graph object but not a process restart. Add `langgraph-checkpoint-postgres` when the FastAPI service lands.
8. **Canonical job key can over-match.** Two different "Java Developer" openings at one company in one city share a key and the second is refused. Needs a user override.
9. **Submission confirmation is a generic regex.** Anything else is recorded as `submitted_unconfirmed`.
10. **Classifier accuracy is measured on 41 labels only.** 100% there; real-form accuracy is unknown until a corpus from real pages exists.
11. **Legacy scripts still give Qwen action tools.** `app/mcp/browser_agent.py` binds `browser_navigate` to the model. Left untouched as an experiment; do not build on it.
