# Product status

Updated with every push. **Works** means seen working with the real models (Qwen3 4B, the
embedding model, Mirage) in a real browser on the laptop. Anything else says what it is:
built, tested on fakes, run in the reviewer's layer, or not started.

The cloud machine that writes most of this code has no browser and no models, so a change
made here can move a feature to "built" or "tested on fakes", never to "works". Only a run on
the laptop does that.

Last update: 23 Dec 2026, round 5 part 3 (take control at any time, and learning from it), pushed
after part 2 (`17d358e`). The reviewer's statuses below are from round 5, at `6fdb833` in real
Chromium; the "Since" column says what parts 1 to 3 changed. None of it ran in a real browser or a
real window here: the stand-in browser, jsdom and recorders in place of Windows' window calls.

| Feature from the vision | Status on 23 Dec 2026 (reviewer, round 5, at `6fdb833`) | Since (parts 1 to 3, not yet run on the laptop) |
|---|---|---|
| Start from a fresh clone | Works: 389 passed from a clean copy | Still checked before every push. |
| Profile, documents and resume search | Works on the laptop | No change. |
| Read a job and score it with reasons | Works on the practice job | No change. |
| Fill the form and attach the resume | **Fails as pushed: every fill ended with `Unknown key: "F23"`.** Works with the reviewer's key change: "60 days", restart and resume attached again all work | The barrier uses ScrollLock and Pause, as the reviewer did. The stand-in browser refuses keys Playwright doesn't know, so the default suite would have caught this. A next page that doesn't load is said in plain words and handed to you (take control, then Continue). |
| Write answers from the resume | Works on the practice job | No change. |
| Remember the user's answers | Works on the practice job | No change. |
| Ask before submitting | With the key change: 10 of 10 round 4 gates, 17 of 21 Continue tests (4 failed on wording only), 8 new ways around the barrier sent nothing | The four Continue tests accept the harness's reason, which is shown instead of "first time". Round 3 r2, r3 and r4 answer "next" (the reviewer's diff). Real browser not run here. |
| One-screen flow | Works with the key change: run, "60 days", edit a draft, restart, submit | **The floating island** (`app/island.py`, `ui/src/island.tsx`): its own always-on-top window at the top centre, opened by the launcher. One line while working (blue); opens by itself to ask (yellow, one question at a time with "Remember this for next time"), to review (every value, drafts editable, nothing sent until its submit button) and when a run ends (green, or red when stopped). Take control while it waits: it shrinks to "You have control" and the agent does nothing in the browser; Resume reads the page again, keeps what you changed and carries on (at the review, a fresh review). The agent's browser comes to the front when a run starts. The practice job moved under Details. Tested on the stand-in browser and in jsdom; **no real window opened here, and not run on Windows.** |
| Take control and learn from it | Take control only while waiting (reviewer's layer); learned skills were never reused | **Take control at any time** (island, or Home in the browser): the agent stops at its next browser action and does nothing there until Resume. On Resume it reads the page, keeps what you changed and carries on from there. What you clicked and chose (never what you typed, passwords or codes) is turned into steps shown in plain words with **Keep** and **Forget**; nothing useful or allowed means no question. **Reuse:** the same obstacle on the same site gets "I learned this last time. Do it?"; after two good runs it is done without asking, and the island says so. A skill never submits, signs in or ticks a declaration, and runs with the send barrier on. Stand-in browser and jsdom only; **not run in a real browser**; the model's step extraction was scripted, not Qwen. |
| Find jobs by itself | Built, never tested on a real site | No change. |
| Pick between several resumes | Built, tested with one resume only on the laptop | No change. |
| Learn by watching the user | Built, but learned skills are not reused | See "Take control and learn from it". |
| Mirage reads the screen | Fixed in code at `325f7a3` | No change. |
| Date pickers and custom widgets | Partly built | No change. |
| Tailored resume for each job | Not started | No change. |
| Fill a real job site | Never done | No change. |

## What ran where for this push

Real browser: **nothing**. This container cannot download a browser, and doing it another way
was refused. Every test that needs one is marked `integration` and was reported as not run.

Fakes, jsdom and PostgreSQL 16 (cloud): the default suite, listed in the report on the task and
in `docs/PROGRESS_LOG.md`. jsdom runs the harness and the page's own scripts, but it is not a
browser: no layout, no real focus, no navigation.
