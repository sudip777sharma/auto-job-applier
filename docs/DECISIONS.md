# Decisions

**D1 The harness owns every browser action; the model gets none.** A 4B model choosing actions from page text is the main prompt-injection path.

**D2 Rules first, model second.** The 14-field test form plans in about 0.5 ms with no model calls. Unknown fields go to Qwen once, in one batched call.

**D3 LangGraph as an explicit state machine.** Human input only through interrupt-only nodes; resume payloads must be non-empty.

**D4 pgvector when available, Python cosine otherwise.** Embeddings are stored as portable REAL[]; a `vector` column is added when the extension exists. A personal corpus of a few hundred chunks is fast either way (about 3 to 5 ms in tests).

**D5 Embeddings through Ollama (`all-minilm`).** One inference server for Qwen and embeddings; about 46 MB. Keyword-only search works without it.

**D6 Field inventory and action capture through an init script and console lines.** Playwright MCP has no tool to read input types or observe a person's actions without `browser_evaluate`, which stays forbidden. The init script writes structured console lines; typed text is never recorded.

**D7 Grounding is checked by code.** Numbers, capitalised terms and known technologies in a generated answer must appear in its cited sources.

**D8 Resume chosen by content, not file name.** Near ties go to the user unless a resume preference breaks them.

**D9 Domain approvals instead of a fixed allowlist.** Nothing is approved by default except localhost; job boards and ATS hosts are offered as one-click suggestions.

**D10 Single browser, serialized tasks.** One dedicated profile, one task at a time; simpler and closer to how a person browses.

**D11 Plain SQL with psycopg 3.** Deduplication lives in partial unique indexes so concurrent processes can't race past it.
