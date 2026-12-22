# Known issues

1. **Nothing has run against a real browser, Qwen3 4B, the embedding model or Mirage.** The cloud machine can't download browsers or models. All browser tests use `tests/fakes.py`, which mirrors Playwright MCP 0.0.88's output format, and all model tests use scripted responses.
2. **Site adapters are written from public URL formats, not from live pages.** See COMPATIBILITY.md. Expect fixes after the first live run.
3. **The harness needs MCP started with `--init-script`.** The launcher does this when it starts MCP. An MCP server you started yourself without it gives no field inventory, no upload verification and no demonstration capture.
4. **Harness console lines can be spoofed by page scripts.** They're treated as evidence: inventory only adds hints to fields that exist in the snapshot, and recorded actions only become a skill after you confirm it and a dry run passes.
5. **Mirage's output format is assumed.** `app/vision/observer.py` accepts several shapes; if the installed package returns something else, visual evidence will be empty (it never breaks the workflow).
6. **Embedding model.** Vector search uses Ollama's `all-minilm` (about 46 MB, 384 dimensions) if pulled. Without it, retrieval is keyword-only. Pulling it is your call.
7. **Screenshot paths.** `browser_take_screenshot` writes on the MCP machine; whether MCP accepts an absolute filename outside its output dir is unverified.
8. **Skill replay is manual.** Validated skills are stored and listed, but the workflow doesn't yet pick one automatically when the same blocker returns.
9. **No tailored resumes yet.** Resume choice is by content coverage among your uploaded resumes.
10. **Canonical job key can over-match** (two openings with the same title, company and city).
11. **Grounding check is strict.** It rejects answers containing any capitalised term or number not in the cited sources, so some correct answers will go to you.
12. **One browser task at a time.** Discovery and applications share the agent browser and are serialized.
13. **Legacy scripts** (`app/graph.py`, `app/mcp/browser_agent.py`) still give Qwen browser tools. They aren't used by the product; delete them when convenient.
