# How it is tested

Made-up people, companies and answers only. No test touches a company's site or sends an application.

## Without a browser

```
cd agent-service
AJA_TEST_DATABASE_URL=postgresql://USER:PASSWORD@localhost/aja_test python -m pytest
```

About 780 tests in under three minutes. Each test with a database gets a schema of its own. Three stand-ins replace what is slow or outside:

- `tests/fakes.py` answers like Playwright MCP 0.0.88 and refuses what the real one refuses, for example unknown keys.
- jsdom runs the real script from `browser-harness/` and the real island (`ui/test/island_check.mjs`).
- Scripted replies replace the models, including replies that try to make something up.

`tests/data/real_questions.json` holds 639 questions, with their choices, from 214 open forms. Each has to be understood as expected.

## In real Chromium

```
python -m pytest -m integration
```

About 90 tests in six minutes. They need:

| Variable | What |
|---|---|
| `AJA_TEST_DATABASE_URL` | a PostgreSQL database for tests |
| `AJA_MCP_URL` | a running Playwright MCP with `--init-script browser-harness/aja-harness.js` (default `http://127.0.0.1:8931/mcp`), and `test-pages/` served on port 8765 |
| `AJA_TEST_MCP_ARGS` | more arguments for the browser services that tests start themselves, for example `--headless --no-sandbox --executable-path /path/to/chromium` |
| `AJA_TEST_PLAYWRIGHT` | the folder of `playwright-core`, for the tests with the extension |
| `AJA_TEST_REACT` | a `node_modules` folder with `react`, `react-dom`, `react-select` and `esbuild`, for the Greenhouse-like page |

What they cover:

- **Layouts of real forms** (`test_board_layouts.py`, `test-pages/boards/`): Greenhouse, Lever and Ashby pages rebuilt from what the real ones looked like, with their slow uploaders, searched city lists and mailed codes. The Greenhouse page with React follows the real page's own code: lists open on key-up or mouse-up and never on key-down, a chosen country shows only its flag and code, the phone number is spaced anew, and an upload whose connection breaks hangs without a word.
- **The whole way** (`test_own_chrome.py`): the app fills a form in one Chromium, the extension fills it in another, a stand-in for the user presses Submit, and the app notices. Once with a refusal in between.
- **Two windows** (`test_ahead.py`): three forms, sent one after another, with the wait between them measured.
- **Nothing is sent by accident** (`test_review_gates*.py`, `test_browser_continue.py`): pages that try to send when "Next" is pressed, change after the review, or lose the connection.

## On the laptop

Real forms are the last check, and only the user sends them. What was seen there is in [PRODUCT_STATUS.md](PRODUCT_STATUS.md).
