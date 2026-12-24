# Decisions

Newest first. The reasons behind the whole design are in [ARCHITECTURE.md](ARCHITECTURE.md).

**24 Dec 2026: versions arrive by themselves.** The user doesn't want to be in the loop, and an update by hand needed his laptop to be connected at the right moment. Only a version that is marked after all checks is taken, and one that doesn't start is put back.

**24 Dec 2026: the app widens its list of companies itself.** After one good round, the best jobs of 125 companies are used up. A scan by hand would be out of date in a month.

**24 Dec 2026: a second browser window fills the next form.** The user wanted speed "with the same accuracy". A faster model would have cost accuracy, and the model is rarely asked anyway. Hiding the wait behind the user's reading time costs neither.

**24 Dec 2026: Lever and Greenhouse forms end in the user's own Chrome.** Lever refused four applications from the agent's browser. Hiding the automation was not an option. The extension only fills; the user presses Submit.

**24 Dec 2026: what a rule picks is not remembered.** A wrong pick (Node.js as the main language of a Java developer) had been saved like the user's own answer. A rule costs nothing to run again.

**24 Dec 2026: no graph database for memory.** Facts with their history, answers with search by meaning, and dated work entries cover every question on 214 real forms.

**24 Dec 2026: consents are shown on the review and ticked after the press that sends**, instead of being asked for one by one before it.

**24 Dec 2026: jobs come from public job lists, not from job boards.** Naukri's and Indeed's terms forbid automated tools. Greenhouse, Lever and Ashby publish their lists for this purpose.

**23 Dec 2026: the model no longer guesses what a box means.** It was slow and mostly wrong. Rules and the page's own markup do it, and what they don't know is asked.

**D11 Plain SQL with psycopg 3.** Duplicate applications are prevented by partial unique indexes, so two processes can't race past them.

**D9 Sites are approved, not trusted.** Nothing is opened for filling before the user chose a job there.

**D8 The resume is chosen by content, not by file name.**

**D7 Written answers are checked by code.** Numbers, names and technologies must appear in the lines they cite.

**D6 A script of our own runs in the agent's pages** and reports through console lines what the browser tool can't tell. The tool that runs any JavaScript stays forbidden.

**D5 Embeddings through Ollama** (`all-minilm`). One server for both models.

**D4 pgvector when it is installed, Python otherwise.** With a few hundred pieces of text both are fast.

**D3 LangGraph with interrupts.** A step that waits for the user does nothing else, so nothing runs twice when it goes on.

**D2 Rules first, model second.**

**D1 Code acts in the browser, never the model.** Page text can't talk its way to an action.
