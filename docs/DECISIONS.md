# Decisions

## D1 Harness calls MCP directly; the model gets observation tools only (2026-12-22)
The old `browser_agent.py` bound `browser_navigate` to Qwen. A 4B model choosing browser actions from page text is the main prompt-injection path. The harness now owns every action; Qwen will be called as a function that returns a classification or a draft, which the planner validates.

## D2 Rules first, model second
Known fields are decided by anchored regex rules (`app/forms/classifier.py`). Planning the 14-field test form takes about 0.5 ms with zero model calls. A miss becomes a question, not a guess: one extra question costs seconds, a wrong answer on an application costs the application.

## D3 LangGraph as an explicit state machine, not a ReAct loop
Each transition is a node or a conditional edge. Human input happens only through `interrupt()` in dedicated nodes. Resume payloads must be non-empty dicts (LangGraph treats `{}` as an empty interrupt-id map and resumes nothing).

## D4 No pgvector for the candidate profile in V1
The profile is a few dozen structured facts; exact lookup by key is correct and cheaper than similarity search. Revisit for resume and project text when it no longer fits a 4k-token prompt for Qwen.

## D5 Plain SQL with psycopg 3
Five tables. The deduplication rule lives in a partial unique index so two processes cannot race past it. An ORM would hide that.

## D6 Read the MCP schema at connect time
Playwright MCP renamed the element field from `ref` to `target` (0.0.88 uses `target`). The gateway reads the live schema of `browser_fill_form` and `browser_click` and adapts, and fails fast if neither exists.

## D7 User-only fields are never relayed
If a resume payload contains an answer for a declaration, credential or protected-attribute field, it is refused and logged; the user ticks or types it in the browser.
