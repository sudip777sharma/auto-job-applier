# Review gates

Owner: the reviewer. The implementing agent reads this file and does not edit it.
Reviewed: commit `617fc38`, branch `claude/deterministic-form-engine`, 22 December 2026. (Previous review: `da0a959`.)

**Verdict: not ready for a real job application.** Commit `617fc38` added about 7,900 lines of product around the form workflow. None of the ten Gate 0 defects changed, and the product layer adds eight more failing cases. Freeze features until both gate files pass.

## Evidence for `617fc38`

| Check | Result |
| --- | --- |
| Default suite, no PostgreSQL | 147 passed, 22 skipped |
| Default suite, PostgreSQL 16 | 168 passed, 1 skipped |
| `test_review_gates.py`, real Chromium | 1 control passed, **10 failed** (unchanged) |
| `test_review_gates_product.py`, real Chromium | **8 failed** |
| UI build, launcher health check, API start (Linux) | Work |
| Full flow on a simple local form, with a fast stub model and MCP started from the project root | Reaches review, uploads the resume, submits once |
| Same flow with the launcher's working directory | Fails at resume upload |
| Same flow with an 8 s model call | Browser session lost, 3 of 3 runs. A 3 s call is fine. |
| Live Greenhouse posting, read only | Used to shape test p3. Nothing was filled. |
| Qwen3 4B, Mirage, Windows, any real application | Not tested |

## Gate 0: fix these before adding any feature

Run with `pytest -m integration tests/test_review_gates.py`. Order is by harm.

| Test | What happens today | Where | Direction |
| --- | --- | --- | --- |
| g8 | A crash after the submit click, then a restart, **submits twice**. `_used_nonces` lives in memory and the submit node re-runs. | `gateway.submit`, `submit` node | Record "submit attempted" durably before the click. On restart with that record, never click: go to `submitted_unconfirmed` and ask the user. |
| g4 (2 cases) | The page changes after review and the old approval still submits. Only URL and ref are compared. | `gateway.submit` | Bind approval to a digest of job heading, all field values and the submit control. Recompute right before the click. |
| g5 | Name and email are typed into an iframe on a host outside the allowlist. | `gateway.snapshot`, `fill_fields` | Resolve each ref to its frame origin and check that host for fill, click, upload and submit. |
| g3 | A form with empty `Phone*` and essay fields goes to review with no mention of them, then submits. (`Resume*` is now reported on simple forms, but not on the Greenhouse shape in p3.) | `fill_known`, `review` | Treat `*` as required. Show every empty or skipped field in the review, required or not. |
| g6 | The candidate's own name and phone go into "Emergency contact". | `classifier`, `planner` | Pass the group name to the classifier. An unknown section means ask. |
| g1 | One custom dropdown stops every field after it, and the task ends `stuck`. | `engine` | Isolate failures per field. Drive custom dropdowns as open, type, pick, verify. |
| g2 | A multi-step form asks for approval with no submit button, then cancels. | `route`, `prepare_review` | Model steps: fill, verify, Next, observe. Review only on the final step. |
| g7 | The user's answer is lost when the page re-renders, because answers are keyed by ref. | `ApplicationState.answers` | Key answers by a stable field identity (frame, group, label, role, position). |
| g9 | `click()` will press a submit control that is a styled `div`. | `_refuse_submit_like` | Check every role, not only button and link. |

Also fix:

- `FastMcpToolClient` errors print only "browser_navigate failed". Include the server's message.
- `fastmcp` is imported directly but installed only through `langchain[mcp]`. Declare it, and add a lock file.
- `CLAUDE.md` and `docs/PROJECT_HANDOFF.md` are not on either remote branch. Commit them, or a cloud session will never see them.

## Gate 0b: product layer

Run with `AJA_TEST_DATABASE_URL=... pytest -m integration tests/test_review_gates_product.py`, with MCP started by the launcher.

| Test | What happens today | Where | Direction |
| --- | --- | --- | --- |
| p1 | Model calls are synchronous inside async code. They freeze the whole API, and Playwright MCP closes the session after 5 s without a ping reply. On a CPU this would hit most Qwen calls. | `OllamaLlm`, `discover`, workflow nodes | Make the client async or run it in a thread. Do not just raise the ping timeout: the UI would still freeze. |
| p2 | Resume upload is refused: "outside allowed roots". The launcher runs MCP in `agent-service`, but resumes live in `data/private/documents`. | `launcher.start_mcp` | Give MCP a working directory that contains only the upload folder. Do not use `--allow-unrestricted-file-access`. |
| p3 | A form shaped like a live Greenhouse page goes to review with an empty essay, visa answer and resume unmentioned, and no submit button, because "Apply" and "Submit application" both look like submit. | `fill_known`, `inventory` | Read required markers from nearby text. Choose the submit button that belongs to the form. Match file inputs by group, not button name. |
| p5 | Any website open on the laptop can plant a resume in the API, and can read the whole profile through DNS rebinding. | `api/main.py` | Check Host and Origin, and require a per-launch token. |
| p6 (2 cases) | The grounding check accepts "5 years" because the source contains "2015", and accepts "led a large team" with no support. | `grounding.py` | Match whole tokens, not substrings. Require support for content words. Always show the source beside the sentence at review. |
| p4 | Applying before a domain is approved leaves a live row, so the retry after approval is refused as a duplicate. This is the normal first run. | `open_page` | Check the domain before creating the application, and mark failed runs as failed. |
| p7 | A job description that mentions Cloudflare is treated as a CAPTCHA page. | `adapters._CHALLENGE` | Look for challenge elements, not words in the job text. |

Not in a test yet, fix as well:

- Employers receive the resume as `<64 hex characters>.pdf`. Upload a copy with a human file name.
- The launcher runs `@playwright/mcp@latest`, but the parser depends on one output format. Pin 0.0.88.
- Remove Indeed apply from the plan. Its job seeker terms (A.3.5) prohibit bots for Indeed Apply.

**Pass for 0 and 0b:** both gate files pass unchanged in a real browser, and the default suite still passes with PostgreSQL.

## Gates 1 to 5: one working path before breadth

Each gate needs evidence from the environment named. "Implemented" is not evidence.

1. **One real form, filled and not submitted.** One Greenhouse-hosted application page, chosen by the user, in the dedicated profile on the Windows laptop. Pass: on 5 different postings, zero wrong values, every blank field listed, resume attached and its filename verified. The user reviews and closes the page.
2. **Survives a restart.** PostgreSQL checkpointer and the application lifecycle wired in. Pass: kill the process at each node and resume with no lost answer, repeated navigation or second submit.
3. **First real submission.** A job the user truly wants, approved by the user. Pass: one submission, a stored record of what was sent, and the employer's confirmation received.
4. **Qwen earns its place.** Drafts for open questions, each sentence tied to evidence. Pass on a fixed set of 30 real questions: zero unsupported claims, and median time per form recorded on the laptop. Start by putting the resume text in the prompt. Add embeddings only if that measurably fails.
5. **Discovery and matching.** Public Greenhouse, Lever and Ashby job feeds, deduplicated and ranked with reasons. Pass: the user agrees with at least 8 of the top 10.

After gate 5: minimal web UI, tracker, then demonstration learning. Mirage stays out until a logged real form fails for a reason that only vision can fix.

## Rules for the implementing agent

- Do not edit, skip or loosen `tests/test_review_gates.py` or `tests/test_review_gates_product.py`.
- If a gate looks wrong, record why in `docs/KNOWN_ISSUES.md` and leave it failing.
- One gate per branch. No scaffolding for later gates.
- For every bug found on a real page, save a sanitised copy of the page as a fixture first, then fix it.
- Report results as: command, environment, output. Say which of fake, local service or real site it was.
- No automation of Indeed Apply. No bypass of CAPTCHA, OTP or bot checks anywhere.
