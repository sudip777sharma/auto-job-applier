# Known issues

0. **The 15 browser gates of the review have not run since the fixes.** This cloud machine has no Chromium. Each fix has a fake-browser test (`tests/test_review_fixes.py`), but the fake runs no JavaScript and only prints the format Playwright 0.0.88 is documented to print. Run both gate files on the laptop before calling any of them passing.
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
11. **Grounding check is strict.** It rejects an answer if any number (as a whole token), capitalised term, technology or other content word is missing from the cited sources, apart from neutral verbs like "built" and "worked". Paraphrases ("developed APIs" for "built REST services") will go to you.
12. **One browser task at a time.** Discovery and applications share the agent browser and are serialized.
13. **Legacy scripts** (`app/graph.py`, `app/mcp/browser_agent.py`) still give Qwen browser tools. They aren't used by the product; delete them when convenient.
14. **Frame addresses come from the framed page.** A form in an iframe is filled only if the frame's `/baseURI` is on an approved host. A hostile frame can set its own base URI with `<base href>`; checking the frame's true origin would need page JavaScript, which the harness never runs.
15. **After a crash during submit, you decide.** If the process stops after the submit click was attempted, the restart never clicks again and marks the application `submitted_unconfirmed` with the event `submit_attempt_found`. Check the employer's site or your mail; the tracker lets you set the real status. The ledger lives in `data/private/state/submits`.
16. **A re-review after any page change.** An approval covers the URL, headings, every field value and the submit button. A page that changes on its own (a clock, a counter in a heading) will ask for approval again each time.
17. **Launch token.** The API needs the link the launcher prints (`/?k=...`); a bookmark of the bare address gets 401s. In Vite dev mode, open the launcher's link once on `127.0.0.1:8000`, then use `http://127.0.0.1:5173` (cookies are per host, not per port; `localhost` is a different host).
18. **Custom dropdowns are a heuristic.** Open, type, pick the single matching option, verify. Widgets that need a keyboard selection or that render options outside the accessibility tree go to you.
19. **Multi-step forms** advance only through one unambiguous Next/Continue button, at most 10 steps, and only when nothing on the step is left to ask. A step whose only way forward is a submit-like word ("Confirm and continue") goes to you.
20. **Indeed.** Indeed Apply is refused (terms A.3.5). Indeed *discovery* still reads search pages in the agent browser; whether Indeed's terms allow even that has not been checked.
21. **`CLAUDE.md` and `docs/PROJECT_HANDOFF.md` are not in the repository.** The review asks for them to be committed; they exist only on the laptop, so this session could not add them.
22. **`requirements.lock`** was generated on Linux with `uv pip compile --universal --python-version 3.13`; the Windows install from it has not been tried.
