# Review gates

> Kept as history: the reviewer's checks of the first versions. They still run with every check, see [TEST_STRATEGY.md](TEST_STRATEGY.md).

Owner: the reviewer. The implementing agent reads this file and does not edit it.
Reviewed: commit `da550a9`, branch `fix/review-gates`, 22 December 2026. (Earlier reviews: `617fc38`, `da0a959`.)

**Verdict: Gates 0 and 0b pass. Not ready for a real application, because Gate 0c fails, including an unapproved submission.**

## Evidence for `da550a9`

| Check | Result |
| --- | --- |
| Gate files compared with the reviewer's originals | Identical |
| Default suite, PostgreSQL 16 | 200 passed, 1 skipped |
| Gate 0 and 0b, real Chromium, MCP started by `launcher.start_mcp` | **19 of 19 passed** (18 former failures and the control) |
| Whole product through its own launcher, 8 s model calls, simple local form | Resume attached as `My Resume.pdf`, reviewed, submitted once, API stayed responsive |
| Gate 0c, `test_review_gates_round3.py`, real Chromium | 2 passed, **11 failed** |
| Qwen3 4B, Mirage, Windows, any real application | Not tested |

The launcher ran on Linux with a wrapper that adds headless flags and uses a local copy of MCP 0.0.88.

## Gate 0c: found in round 3

Run with `AJA_TEST_DATABASE_URL=... pytest -m integration tests/test_review_gates_round3.py`. Order is by harm.

| Test | What happens today | Where | Direction |
| --- | --- | --- | --- |
| r1 | **Submits without approval.** "Continue" on a one-page form is treated as Next. The page was submitted 10 times, once per allowed step. New in this branch. | `_choose_next`, `next_step` | Advance alone only when the control cannot submit the form (`type=button`, reported by the harness). For a submit-type or unknown control, ask the user first. After any click, stop if the page shows a confirmation or did not move to a new step. Never click the same step twice. |
| r11 (2 cases) | "I have worked with Kafka in production" is accepted with no evidence, because the question names Kafka. "5 years of Python" is accepted from "5 bugs" and "two years of Java". | `check_grounding` | The question is not evidence. A number must match together with its unit and subject. Treat this check as a filter, and make the user confirm each generated answer. |
| r10 | A custom dropdown changes from Pune to Patna after review, and the old approval still submits. | `review_digest` | Include the displayed value of custom dropdowns and the attached file names. |
| r6 | The candidate's name and phone go into "Emergency contact" when the section is a heading, not a fieldset. | `_collect_fields` | Use the nearest preceding heading as the section when there is no named group. |
| r5 | An answer given for the current job is reused for the previous job on the next step. | `field_keys` | Add the step (URL and heading) to the key. |
| r3 | Fields left empty on earlier steps are missing from the final review. | `fill_known` | Accumulate `empty` and `on_page` across steps, as `filled` already does. |
| r7b | The asterisk is missed when the dropdown is nested a few levels below its label, which is how Greenhouse builds it. | `_required` | Look at ancestors' earlier siblings up to the field container, or have the harness report it. |
| r7 | After the user picks a dropdown option in the browser, the agent asks again until it gives up. | `fill_known`, `_is_empty` | Read the displayed value next to the input. |
| r8 | A dropdown that loads options in 0.7 s is reported as having no match. | `_pick_custom_option` | Poll for options for about 3 s. |
| r9 | A newsletter box in the footer hides the submit button. | `_choose_submit` | Use the submit control in the same form as the filled fields. |

r2 and r4 pass today. They are there to stop regressions while fixing r3 and r5.

**Pass:** all three gate files pass unchanged in a real browser, and the default suite passes with PostgreSQL. Without a browser, push and say "not run". That was handled correctly last time.

## Gates 0 and 0b: passed, keep them passing

`test_review_gates.py` and `test_review_gates_product.py` cover double submission, stale approval, foreign frames, empty fields, other people's sections, dropdown isolation, multi-step forms, re-renders, slow models, resume upload, domain retry, API access and invented claims.

Still open: `CLAUDE.md` and `docs/PROJECT_HANDOFF.md` are not in the repository. The user has to commit them.

## Gates 1 to 5: one working path before breadth

Each gate needs evidence from the environment named. "Implemented" is not evidence.

1. **One real form, filled and not submitted.** One Greenhouse-hosted application page, chosen by the user, in the dedicated profile on the Windows laptop. Pass: on 5 different postings, zero wrong values, every blank field listed, resume attached and its filename verified. The user reviews and closes the page.
2. **Survives a restart.** PostgreSQL checkpointer and the application lifecycle wired in. Pass: kill the process at each node and resume with no lost answer, repeated navigation or second submit.
3. **First real submission.** A job the user truly wants, approved by the user. Pass: one submission, a stored record of what was sent, and the employer's confirmation received.
4. **Qwen earns its place.** Drafts for open questions, each sentence tied to evidence. Pass on a fixed set of 30 real questions: zero unsupported claims, and median time per form recorded on the laptop. Start by putting the resume text in the prompt. Add embeddings only if that measurably fails.
5. **Discovery and matching.** Public Greenhouse, Lever and Ashby job feeds, deduplicated and ranked with reasons. Pass: the user agrees with at least 8 of the top 10.

After gate 5: minimal web UI, tracker, then demonstration learning. Mirage stays out until a logged real form fails for a reason that only vision can fix.

## Rules for the implementing agent

- Do not edit, skip or loosen any `tests/test_review_gates*.py` file.
- If a gate looks wrong, record why in `docs/KNOWN_ISSUES.md` and leave it failing.
- One gate per branch. No scaffolding for later gates.
- For every bug found on a real page, save a sanitised copy of the page as a fixture first, then fix it.
- Report results as: command, environment, output. Say which of fake, local service or real site it was.
- No automation of Indeed Apply. No bypass of CAPTCHA, OTP or bot checks anywhere.
