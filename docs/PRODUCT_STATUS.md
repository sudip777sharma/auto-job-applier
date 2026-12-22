# Product status

Updated with every push. **Works** means seen working with the real models (Qwen3 4B, the
embedding model, Mirage) in a real browser on the laptop. Anything else says what it is:
built, tested on fakes, run in the reviewer's layer, or not started.

The cloud machine that writes most of this code has no browser and no models, so a change
made here can move a feature to "built" or "tested on fakes", never to "works". Only a run on
the laptop does that.

Last update: 22 Dec 2026, push of `fix/review-gates` after `325f7a3` (round 4: s1 to s5 and
the small items). The reviewer's statuses below are from round 4, at `325f7a3`; the "Since"
column says what this push changed, none of it run on the laptop or in a real browser yet.

| Feature from the vision | Status on 22 Dec 2026 (reviewer, round 4, at `325f7a3`) | Since (this push, not yet run on the laptop) |
|---|---|---|
| Start from a fresh clone | Fails: `app/llm/resume_answers.py` was never committed (`.gitignore` hid every file with "resume" in its name) | Fixed: the resume rules now cover document files only (`.pdf`, `.docx` and the like, and resume or CV text, image and JSON files), and the module is committed. `scripts/fresh_clone_check.sh` clones the branch into an empty folder, installs and runs the default suite; it passed before this push. |
| Profile, documents and resume search | Works on the laptop | A link typed without `https://` (`linkedin.com/in/name`) gets it added instead of being refused. |
| Read a job and score it with reasons | Works on the practice job | No change. |
| Fill the form and attach the resume | Works, but after a restart the resume isn't attached again while the review says it is, and "60 days" in a number box shows raw Playwright error text | A reopened page, or one that shows no chosen file, gets the resume attached again; the review's resume line comes from what the page shows. A number box gets the number from the answer ("60 days" goes in as 60); an answer with no single number, or a value the page refuses, is asked again in plain words. |
| Write answers from the resume | Works on the practice job | No change. |
| Remember the user's answers | Works on the practice job | A bare link is saved with `https://`. |
| Ask before submitting | **Fails: 6 of 12 new Continue pages submitted without approval** | New rule: the first time a Next or Continue button appears on a site's step, the agent asks, and remembers your yes for that site and step. The harness's judgement can only add a reason to ask; it no longer lets a button through. Before pressing an approved Next, the agent turns on a send barrier in the page that blocks submit events, `form.submit()`, `requestSubmit()`, non-GET `fetch` and XHR, and `sendBeacon`; if the page tries to send, the run stops, tells you what was blocked, and forgets the approval. The barrier is off only for the approved final submit. Tested on fakes and in jsdom; real browser **not run**. Real sites stay off (`AJA_FILL_REAL_SITES=0`). |
| One-screen flow | Works, except: edits plus a restart end the run as "stuck"; the consent question doesn't say which window | Only fill rounds in a row that change nothing count toward giving up. A question only you can answer says it's the separate Chrome window this app opened, marked "Agent browser" at the bottom-left. |
| Find jobs by itself | Built, never tested on a real site | No change (section 6, after the Greenhouse check). |
| Pick between several resumes | Built, tested with one resume only on the laptop | No change. |
| Learn by watching the user | Built, but learned skills are not reused | No change. |
| Mirage reads the screen | Fixed in code at `325f7a3` | No change. |
| Date pickers and custom widgets | Partly built | No change. |
| Tailored resume for each job | Not started | Not started. |
| Fill a real job site | Never done | Never done. Next after this round: the reviewer's laptop run, then one real Greenhouse form without submitting. |

## What ran where for this push

Real browser: **nothing**. This container cannot download a browser, and doing it another way
was refused. Every test that needs one is marked `integration` and was reported as not run.

Fakes, jsdom and PostgreSQL 16 (cloud): the default suite, listed in the report on the task and
in `docs/PROGRESS_LOG.md`. jsdom runs the harness and the page's own scripts, but it is not a
browser: no layout, no real focus, no navigation.
