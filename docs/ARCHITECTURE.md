# Architecture

The app finds software jobs that fit you, fills their application forms with what it knows about you, asks only what it can't know, and sends nothing without your press. Everything runs on your laptop: the app, the database, the models and the browsers. Only the companies' sites, their public job lists, and your own public GitHub and portfolio pages are read over the internet.

## The picture

```mermaid
flowchart LR
  subgraph YOU["You"]
    ISL["Island<br>one line, opens to ask<br>or to show the review"]
    CHR["Your own Chrome<br>with the helper"]
  end

  subgraph APP["The app (FastAPI, 127.0.0.1:8000)"]
    FIND["Job search<br>app/discovery"]
    PILOT["One form after another<br>app/autopilot"]
    GRAPH["Steps of one application<br>app/workflow, LangGraph"]
    FORM["Form engine<br>app/forms"]
    KNOW["What it knows about you<br>app/profile, app/rag, app/llm"]
    DB[("PostgreSQL")]
  end

  subgraph AGENT["The agent's browsers (Playwright MCP)"]
    A["Window A<br>the form you look at"]
    B["Window B<br>the next form"]
  end

  OLL["Ollama<br>Qwen3 4B, all-minilm"]
  LISTS["Public job lists<br>Greenhouse, Lever, Ashby"]
  SITES["Companies' forms"]
  PUB["Your GitHub and portfolio"]

  LISTS --> FIND --> PILOT
  ISL <--> PILOT
  PILOT --> GRAPH --> FORM
  FORM <--> KNOW
  KNOW <--> DB
  KNOW <--> OLL
  PUB --> KNOW
  FORM --> A & B
  A & B <--> SITES
  GRAPH -- "finished form" --> CHR
  CHR -- "you press Submit" --> SITES
  CHR -- "it arrived" --> PILOT
```

## From a job list to a sent application

```mermaid
sequenceDiagram
  participant You
  participant App
  participant A as Window A
  participant B as Window B
  participant Site as Company's site

  App->>App: read the public job lists, keep what fits, show the best 12
  You->>App: "Fill these"
  App->>A: open form 1, attach the resume, fill, read it again
  A-->>App: what is there, what is missing
  App->>You: questions only you can answer (often none)
  par while you look at form 1
    App->>B: open and fill form 2 up to the same point
  end
  App->>You: review of form 1, every value
  You->>App: press send
  App->>A: tick what you agreed to, press Submit once
  Site-->>A: "thank you", a code, or a picture check
  A-->>App: it arrived
  App->>You: review of form 2, already filled
```

For Lever, and for Greenhouse once the helper is in your Chrome, the last part is different: the finished form opens in your own Chrome, filled with the same values, and you press the site's Submit there.

## How jobs are found

`app/discovery`. No model and no browser.

1. **Read** the public job lists of the companies it knows (Greenhouse, Lever, Ashby), ten at a time. 125 companies came with the app, and it finds more by itself (below).
2. **Leave out** what can't fit by its title and place: another city, another kind of work, too senior, too junior.
3. **Read each posting that is left by rules**: the skills it requires, those it would like, the years, hybrid or remote. Greenhouse gives a text only on the job's own page, so only these are downloaded, and only once: the text and what was read in it are kept until the company changes the job.
4. **Score** from 0 to 100: required skills 45%, years 20%, place 15%, wished skills 10%, title 10%. Asking for your main language adds 8 points. Asking only for other languages takes 18 away, and a specialist product such as Salesforce takes 15.
5. **Show** the best 12 with at least 55 points, at most three per company, each with what matches and what is missing. Jobs you applied to or skipped are left out.

**More companies** (`scout.py`). A public list names about 14,000 companies with a public job list. Most have nothing in your cities. While the app is open and no form is being filled, it looks through them once a month, a few requests at a time, and keeps the ones with a job whose title and place fit. It asks for titles and places only, keeps to each site's robots.txt, slows down when a server asks for it, and leaves a service alone that refuses. When the app is closed in between, it goes on at the same place the next time.

## How an answer is found

For every box on a form, the first line that knows the answer wins. The cheap and certain ones come first.

| | Where the answer comes from | Example |
|---|---|---|
| 1 | A saved fact, matched to the box by rules | name, phone, pay, notice period, gender |
| 2 | Worked out from facts | years of Java from the dates of your jobs, country from your city, "have you worked here before" |
| 3 | Your jobs and school, box by box | company, title and dates of the first work block, your university or the list's "Other" |
| 4 | An answer you gave before, in the same words | "How did you hear about us?" |
| 5 | An answer you gave before, in other words (search by meaning). Very alike: used. Fairly alike: suggested to you | "What is your notice?" and "When can you join?" |
| 6 | A choice from the list by what your resume and GitHub show | "Which languages have you used?" |
| 7 | A choice on a scale, picked by Qwen with the resume line that supports it | "Rate your Spring Boot from 1 to 5" |
| 8 | A text built from lines of your resume. Qwen picks the lines, the words stay yours | "Describe an API you built" |
| 9 | You, once. The answer is kept for the next form | |

What comes from 5 to 8 is marked on the review with its reason. What a rule picks (6) is worked out anew each time, so a mistake in a rule doesn't stay. What you say, and what the model picked and you sent, is remembered.

## What it remembers

All of it is in PostgreSQL on your laptop, and on the page "What I remember about you", where you can change or forget each thing.

| What | Table | Comes from |
|---|---|---|
| Facts, with every earlier value | `candidate_facts` | you, your resume, your public pages |
| Jobs, projects, education | `profile_items` | your resume, your GitHub |
| Answers to questions, with earlier ones | `approved_answers`, `answer_history` | you |
| Documents in pieces, for search | `documents`, `chunks` | resume, GitHub projects |
| Preferences (cities, tailoring) | `preferences` | you |
| Jobs seen, their scores, applications and every step of each | `jobs`, `job_analysis`, `applications`, `application_answers`, `audit_events` | the app |
| Steps learned while you had control | `skills`, `skill_versions`, `skill_runs` | you, by showing |

Search by meaning uses small vectors (`all-minilm`) next to full-text search. There is no graph database: one person's facts, answers and resume are a few hundred rows, and plain tables are enough to find any of them.

Your GitHub and portfolio site are read once a week without signing in. A link you never told the app becomes a fact, and each of your own repositories becomes a project with the languages it is written in. A GitHub project never counts as paid work or as years.

## Two windows, so that you don't wait

Filling a real form takes 10 to 60 seconds. You read a review for about as long. So while you look at one form, the next is filled in a second browser window with a profile of its own, and stops at the same point: your answers or your approval. What you answer or correct on this form goes into that one before you see it. In the test with two real browsers, the next review is there 1.7 seconds after you press send, where it was 5 before.

If the second window isn't there, or fails twice, the forms are filled one after another.

## Your own Chrome

`chrome-extension/`, `app/browser/own_chrome.py`.

Lever refuses applications from a browser that says it is automated, and this app doesn't hide that its browser is. Greenhouse accepts them and then mostly mails a code to type in. In your own Chrome you are an ordinary visitor, because you are one.

- The app fills the form in its own window as always. That is where questions, choices and answers are worked out.
- The finished form goes to a small extension in your Chrome, which puts the same values into the same page and shows a card with what to look at first.
- You check it and press Submit. The extension never presses it, never touches a captcha, and leaves statements for you to tick. What you change there is remembered for the next form.
- For Greenhouse you can also press "Send it from the app instead" in the island.
- The app notices that it arrived and opens the next one.

The extension talks only to the app on 127.0.0.1, with a key that the app wrote into its folder, and gets a form only for the page it belongs to.

## Rules that code enforces

None of these is an instruction to a model. A page's text can't talk its way past them.

| Rule | Where |
|---|---|
| Nothing is sent without your press, and each press sends once, also after a crash | `gateway.submit`, the ledger in `data/private/state/submits` |
| A page that changed after the review has to be reviewed again | `prepare_review`, page digest |
| "Next" is pressed only when nothing can be sent by it: all sending is blocked in the page while it is pressed | `browser-harness/aja-harness.js`, the barrier |
| Statements ("I agree") are ticked only after your press on the review that shows them | `to_agree` |
| Gender, disability and other personal answers are only ever what you said, never worked out and never given to the model | `PERSONAL_KEYS` |
| Passwords, codes, sign-ins and human checks are yours. The app waits | `FieldKind.CREDENTIAL`, `detect_blocker` |
| The model never uses the browser. It answers in a fixed format, and code acts | `MODEL_TOOLS`, `app/llm/client.py` |
| A written answer counts only if its numbers, names and technologies are in the resume lines it cites | `app/llm/grounding.py` |
| Only files from the document store can be uploaded | `check_upload` |
| Only approved sites are opened, and a redirect is checked again | `check_url` |
| Naukri and Indeed: no automated applications, because their terms forbid it and your account is at risk | `NO_APPLY_AUTOMATION_HOSTS` |

## When you take control

Press **Take control** at any time. The agent stops between two actions and does nothing in that window until you press **Resume**. It then reads the page as you left it, keeps what you changed, and goes on. It notes what you clicked and chose, never what you typed. If that would help next time, it shows the steps in plain words and asks whether to keep them. Kept steps are offered for the same obstacle on the same site, and after two good runs done without asking. A learned step can never submit, sign in or agree to something.

## Models

| Model | For what | Why this one |
|---|---|---|
| Qwen3 4B through Ollama | picking resume lines, picking on scales | good at choosing among lines it is given. 9 to 21 seconds per call on this laptop, so it is asked as rarely as possible |
| all-minilm through Ollama | search by meaning, putting the resume in order for a job | small (46 MB) and quick, with no wait you would notice |
| Mirage (optional) | evidence about boxes without a name | rarely needed since the harness reads the page |

Speed comes from not using a model: most forms are filled without a single call.

## Why it is built this way

| Decision | Reason |
|---|---|
| Rules before models | Asked what an unfamiliar box means, the 4B model was slow and mostly wrong, so that is switched off. A rule can be tested on its own, and says nothing when it doesn't know |
| Playwright MCP with a small script of our own in the page | One tool that reads any page as text, plus what it can't tell: input types, attached files, and the barrier against sending |
| LangGraph with checkpoints in PostgreSQL | A form that waits for you is still there after a restart |
| A second window instead of a faster model | The waiting is hidden behind your own reading time, with the same accuracy |
| An extension instead of a hidden automated browser | Hiding the automation breaks the sites' rules and would be caught sooner or later |
| No automatic sending | You are answerable for what is sent in your name, and one wrong answer sent 50 times can't be taken back |
| Plain SQL, one database | Less to install and to break on one laptop |

## How a new version arrives

1. Work is pushed to the branch. Nothing happens on the laptop yet.
2. When every test has passed, `scripts/release.sh` builds the screens and marks the commit in `release.json`.
3. The laptop's start file looks for the last marked version at every start, and when nobody has used the app for half an hour. It never takes one that isn't marked.
4. If a new version doesn't start there, the one before comes back, and the new one isn't tried again.
5. The helper in your Chrome gets its files from the app. Its number follows from the files, so it notices any change and loads itself again.

Your data, answers and settings are not part of a version and stay as they are.

## How it is checked

- About 780 tests without a browser, with stand-ins that behave like the real tools.
- About 90 tests in real Chromium: forms laid out like the real Greenhouse, Lever and Ashby pages, the whole way through two browsers, and the real dropdown library that Greenhouse uses.
- Questions from 214 real forms, which must each be understood as expected (`tests/data/real_questions.json`).
- Test data is made up. No test touches a company's site, and none sends an application.

What works on the laptop and what is still open is in [PRODUCT_STATUS.md](PRODUCT_STATUS.md) and [KNOWN_ISSUES.md](KNOWN_ISSUES.md).
