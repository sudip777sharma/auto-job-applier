# Auto Job Applier

Local-first job search and application assistant: finds and ranks jobs, fills application forms from your verified profile, writes evidence-backed answers, uploads the right resume, and hands control to you for sign-ins, checks, declarations and the final submit.

## Start (Windows)

1. Copy `agent-service/.env.example` to `agent-service/.env` and set `AJA_DATABASE_URL`.
2. `ollama pull qwen3:4b` (and optionally `ollama pull all-minilm` for semantic search).
3. Double-click `start.bat` (or `python -m app.launcher` inside `agent-service`).

The launcher checks PostgreSQL, Ollama, Playwright MCP and Mirage, starts MCP with the dedicated profile and the harness script if it isn't running (its output goes to `data/private/logs/browser.log`), builds the UI when its sources changed, serves the practice job on 127.0.0.1:8766, and opens http://127.0.0.1:8000. `python -m app.launcher --check` only prints the health table.

It also opens the floating island: a small window at the top centre of the screen that stays on top while the agent works in its own browser. It shows one line while working, opens by itself when it needs an answer, when the form is ready to check, or when a run ends, and has Take control and Resume. Set `AJA_ISLAND=0` to keep the panel in the browser page only; if the island can't start, the browser page has the same panel. The practice job (for tests) is under Details.

The Home tab runs everything from one button: read the job, score it, pick the resume, fill the form, draft answers from the resume, then ask only for what is missing and wait for your approval. "Run the practice job" does it on a made-up job on this computer. Real job sites are read and scored but not filled unless `AJA_FILL_REAL_SITES=1`. Mirage is optional: `pip install -r agent-service/requirements-vision.txt`. What works where is in `docs/PRODUCT_STATUS.md`.

If your own MCP server is already on port 8931 without the harness, stop it first so the launcher can start one with `--init-script`.

## First real-site run

1. **Status** tab: everything required shows ok.
2. **Profile**: add your facts (mark them verified), projects and preferences. **Documents**: upload your resumes.
3. **Domains**: approve naukri.com (or the site you'll use).
4. **Jobs**: search Naukri, or paste a job URL. Sign in yourself in the agent browser if asked, then search again.
5. Pick a job, **Apply…**, optionally paste the application form URL.
6. **Application**: answer what it asks; use **Take control** for anything it can't do, then **Hand back**.
7. Check the review, then **Submit** or **Cancel**. The **Tracker** keeps the history.

What has and hasn't been verified is in `docs/COMPATIBILITY.md` and `docs/KNOWN_ISSUES.md`.
