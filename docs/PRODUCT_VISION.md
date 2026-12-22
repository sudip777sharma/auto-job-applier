# Product vision

A local-first assistant that does the repetitive part of job applications and leaves every decision that speaks for the candidate to the candidate.

## What it does

1. The user opens a job page or application form (and signs in themselves when a site needs it).
2. The agent reads the page through the accessibility snapshot.
3. It fills every field it can answer from **verified** candidate facts, in one batch.
4. It asks the user for anything it cannot answer from verified facts, and for approval of sensitive values (salary, date of birth, work authorization).
5. Credentials, OTPs, CAPTCHAs, declarations, consent boxes and protected attributes (gender, caste, disability...) are done by the user in the browser, never relayed through the agent.
6. It shows a review of everything it typed and submits only after an explicit, single-use approval.
7. It records the outcome and refuses to apply twice to the same role.

## Non-goals for V1

- Mass auto-apply. Volume without fit wastes the candidate's reputation with recruiters and risks account bans on job boards.
- Bypassing CAPTCHAs, sign-ins or site rate limits.
- Generating claims about the candidate that aren't backed by a stored, verified fact.

## Status

See `IMPLEMENTATION_PLAN.md` and `COMPATIBILITY.md` for what exists today and what has been verified. This file describes intent, not capability.
