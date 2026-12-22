# Product status

Updated with every push. **Works** means seen working with the real models (Qwen3 4B, the
embedding model, Mirage) in a real browser on the laptop. Anything else says what it is:
built, tested on fakes, run in the reviewer's layer, or not started.

The cloud machine that writes most of this code has no browser and no models, so a change
made here can move a feature to "built" or "tested on fakes", never to "works". Only a run on
the laptop does that.

Last update: 22 Dec 2026, push of `fix/review-gates` after `6edb66e` (sections 1 to 5 and 7 of
the next-round list). The reviewer's statuses below are from the laptop run at `6edb66e`; the
"Since" column says what this push changed, none of it run on the laptop yet.

| Feature from the vision | Status on 22 Dec 2026 (reviewer, at `6edb66e`) | Since (this push, not yet run on the laptop) |
|---|---|---|
| Profile, documents and resume search | Works on the laptop | Facts are checked for shape (an email must be an email). Documents saved before the embedding model was installed are indexed at startup. |
| Read a job and score it with reasons | Works on the practice job | Every reply schema field is required (the cause of empty skills and company "unknown"); the page title reaches the analysis; the company is cut from the job title; old and new city names match. |
| Fill the form and attach the resume | Works on the practice job | Notice period as the number the label asks for; a bold "Emergency contact" line keeps your details out of that section. |
| Write answers from the resume | Works on the practice job, in the reviewer's layer | In the product: motivation and experience questions are built from resume lines the model picks by number; the model may pick none; optional questions nobody's documents answer cost no model call. |
| Remember the user's answers | Works on the practice job, in the reviewer's layer | In the product (app/autopilot/memory.py), with the sensitive-fact rule; a value that doesn't fit its fact is reported, not saved. |
| Ask before submitting | Works, except a `type=button` "Continue" whose script submits | Fixed in code: the harness judges every click, hover and focus script on the button and its ancestors, and the agent asks before pressing anything that may send. Real-browser test written (`tests/test_browser_continue.py`), **not run**. Filling real sites stays off (`AJA_FILL_REAL_SITES=0`) until it passes on the laptop. |
| One-screen flow | Works on the practice job, in the reviewer's layer | In the product as the Home tab, with the practice job served by the launcher; a run waiting for you survives a restart (form reopened, fresh review); drafted answers can be edited on the review screen. The reviewer's four layer files are no longer needed. |
| Find jobs by itself | Built, never tested on a real site | No change (next round). |
| Pick between several resumes | Built, tested with one resume only on the laptop | No change. |
| Learn by watching the user | Built, but learned skills are not reused | No change (next round). |
| Mirage reads the screen | Reads it, but the app loses the text | Fixed in code: reads `string`; `cactus-compute==4.4.0` in `requirements-vision.txt`; telemetry off. |
| Date pickers and custom widgets | Partly built | No change (next round). |
| Tailored resume for each job | Not started | Not started (next round). |
| Fill a real job site | Never done | Never done. |

## What ran where for this push

Real browser: **nothing**. This container cannot download a browser, and doing it another way
was refused. Every test that needs one is marked `integration` and was reported as not run.

Fakes, jsdom and PostgreSQL 16 (cloud): the default suite, listed in the report on the task and
in `docs/PROGRESS_LOG.md`. jsdom runs the harness and the page's own scripts, but it is not a
browser: no layout, no real focus, no navigation.
