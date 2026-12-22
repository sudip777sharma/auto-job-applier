# Product status

Updated with every push. **Works** means seen working with the real models (Qwen3 4B, the
embedding model, Mirage) in a real browser on the laptop. Anything else says what it is:
built, tested on fakes, run in the reviewer's layer, or not started.

The cloud machine that writes most of this code has no browser and no models, so a change
made here can move a feature to "built" or "tested on fakes", never to "works". Only a run on
the laptop does that.

Last update: 23 Dec 2026, round 5 part 1, pushed on its own after `6fdb833`. The reviewer's
statuses below are from round 5, at `6fdb833` in real Chromium; the "Since" column says what
part 1 changed. Part 1 is the reviewer's own key change plus tests, run here only against the
stand-in browser and jsdom, not in a real browser.

| Feature from the vision | Status on 23 Dec 2026 (reviewer, round 5, at `6fdb833`) | Since (this push, not yet run on the laptop) |
|---|---|---|
| Start from a fresh clone | Works: 389 passed from a clean copy | Still checked before every push. |
| Profile, documents and resume search | Works on the laptop | No change in part 1. |
| Read a job and score it with reasons | Works on the practice job | No change in part 1. |
| Fill the form and attach the resume | **Fails as pushed: every fill ended with `Unknown key: "F23"`.** Works with the reviewer's key change: "60 days", restart and resume attached again all work | The barrier uses ScrollLock and Pause, as the reviewer did. The stand-in browser refuses keys Playwright doesn't know, so the default suite would have caught this. A next page that doesn't load is said in plain words and handed to you (take control, then Continue). |
| Write answers from the resume | Works on the practice job | No change in part 1. |
| Remember the user's answers | Works on the practice job | No change in part 1. |
| Ask before submitting | With the key change: 10 of 10 round 4 gates, 17 of 21 Continue tests (4 failed on wording only), 8 new ways around the barrier sent nothing | The four Continue tests accept the harness's reason, which is shown instead of "first time". Round 3 r2, r3 and r4 answer "next" (the reviewer's diff). Real browser not run here. |
| One-screen flow | Works with the key change: run, "60 days", edit a draft, restart, submit | No change in part 1. |
| Find jobs by itself | Built, never tested on a real site | No change in part 1. |
| Pick between several resumes | Built, tested with one resume only on the laptop | No change in part 1. |
| Learn by watching the user | Built, but learned skills are not reused | No change in part 1. |
| Mirage reads the screen | Fixed in code at `325f7a3` | No change in part 1. |
| Date pickers and custom widgets | Partly built | No change in part 1. |
| Tailored resume for each job | Not started | No change in part 1. |
| Fill a real job site | Never done | No change in part 1. |

## What ran where for this push

Real browser: **nothing**. This container cannot download a browser, and doing it another way
was refused. Every test that needs one is marked `integration` and was reported as not run.

Fakes, jsdom and PostgreSQL 16 (cloud): the default suite, listed in the report on the task and
in `docs/PROGRESS_LOG.md`. jsdom runs the harness and the page's own scripts, but it is not a
browser: no layout, no real focus, no navigation.
