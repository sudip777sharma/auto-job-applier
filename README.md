# Auto Job Applier

Finds software jobs that fit you, fills the application forms with what it knows about you, asks only what it can't know, and sends nothing without your press. It runs on your own computer: the app, the database, the models and the browsers.

- How it works and why: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- What works today: [docs/PRODUCT_STATUS.md](docs/PRODUCT_STATUS.md), and what doesn't: [docs/KNOWN_ISSUES.md](docs/KNOWN_ISSUES.md)

## Start (Windows)

You need PostgreSQL, Node.js, Git, Python 3.13 and [Ollama](https://ollama.com).

1. `ollama pull qwen3:4b` and `ollama pull all-minilm`
2. Copy `agent-service/.env.example` to `agent-service/.env` and set `AJA_DATABASE_URL`.
3. Double-click `start.bat`, or run `python -m app.launcher` in `agent-service`.

A small window, the island, opens at the top of the screen. Press **Find jobs for me**, choose from the list, and press **Fill these**.

`python -m app.launcher --check` only says what is running and what is missing.

## The helper in your own Chrome

Some sites take no application from an automated browser. For those, the app hands you the finished form in your own Chrome. The island shows how, the first time it is needed:

1. Open `chrome://extensions` in Chrome.
2. Turn on **Developer mode** and leave it on. Without it Chrome switches the helper off.
3. Press **Load unpacked** and choose the folder that the island names.

## Settings

Set these in `agent-service/.env` or as environment variables.

| Setting | Meaning |
|---|---|
| `AJA_FILL_REAL_SITES=1` | also fill a real site that you started with a link; jobs from the list are filled anyway |
| `AJA_SECOND_BROWSER=0` | one browser window: fill the forms one after another |
| `AJA_ISLAND=0` | no island, the panel stays in the browser page |
| `AJA_FIND_JOBS_AT_START=0` | don't look for jobs at the start |
| `AJA_FIND_COMPANIES=0` | don't look for more companies in the background |
| `AJA_READ_PUBLIC_PAGES=0` | don't read your GitHub and portfolio site |

## Tests

```
cd agent-service
python -m pytest                  # no browser needed; AJA_TEST_DATABASE_URL for the parts with a database
python -m pytest -m integration   # real Chromium, see docs/TEST_STRATEGY.md
```

Test data is made up. No test touches a company's site or sends an application.
