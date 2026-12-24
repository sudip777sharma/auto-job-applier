// Renders the floating island (src/island.tsx) in jsdom against a scripted /api/auto/state, and
// checks what it shows and what it sends. Not a real window: island.py's sizing and staying on top
// are tested in agent-service/tests/test_island.py. Run by agent-service/tests/test_island_ui.py:
//   node ui/test/island_check.mjs <path to jsdom>
import { build } from "esbuild";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import path from "node:path";

const here = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
const { JSDOM } = require(process.argv[2]);

const bundle = await build({
  stdin: { contents: 'import { createRoot } from "react-dom/client"; import { act } from "react"; import { Island } from "./src/island"; import { Memory } from "./src/memory";' +
    'import { createElement } from "react"; globalThis.__mount = (el, page) => act(() => createRoot(el).render(createElement(page === "memory" ? Memory : Island)));' +
    'globalThis.__act = act;', resolveDir: path.join(here, ".."), loader: "tsx" },
  bundle: true, write: false, format: "iife", jsx: "automatic", define: { "process.env.NODE_ENV": '"development"' },
  loader: { ".css": "empty" },
});

const results = [];
const check = (name, ok, detail = "") => results.push({ name, ok: !!ok, detail: ok ? "" : String(detail).slice(0, 300) });

function world(states) {
  const dom = new JSDOM('<!doctype html><body><div id="root"></div></body>', { url: "http://127.0.0.1:8000/#island", runScripts: "outside-only", pretendToBeVisual: true });
  const w = dom.window;
  const sent = [], fits = [];
  let i = 0, quit = 0, down = false;
  w.IS_REACT_ACT_ENVIRONMENT = true;
  w.MessageChannel = MessageChannel;  // jsdom has none; React's act() needs one
  w.pywebview = { api: { fit: (a, b) => fits.push([a, b]), quit: () => { quit += 1; } } };
  w.fetch = async (url, init = {}) => {
    if (down) throw new TypeError("Failed to fetch");
    const method = init.method ?? "GET";
    if (method === "POST") { sent.push({ url, body: JSON.parse(init.body) }); i = Math.min(i + 1, states.length - 1); }
    if (method === "PUT" || method === "DELETE") sent.push({ url, method, body: init.body ? JSON.parse(init.body) : null });
    const body = url.startsWith("/api/auto/state") ? states[i] : url === "/api/memory" ? states[0].memory : { ok: true };
    return { ok: true, status: 200, text: async () => JSON.stringify(body) };
  };
  w.eval(bundle.outputFiles[0].text);
  return { w, sent, fits, get quit() { return quit; }, goDown() { down = true; }, advance() { i = Math.min(i + 1, states.length - 1); } };
}

const base = { url: "", steps: [{ text: "Picking your resume and filling the form", started: 100 }], message: "", saved: [], restored: false,
  busy: false, now: 125, job: { title: "Java Developer", company: "Acme", score: 80, reasons: [], missing: [], errors: [] }, interrupt: null, control: false };
const ask = { ...base, phase: "ask", steps: [...base.steps, { text: "Waiting for your answers", started: 130 }], interrupt: { kind: "needs_input", task_id: "t", questions: [
  { ref: "e6", label: "Notice period (in days)", role: "textbox", options: [], outcome: "needs_user", reason: "not in your profile", proposed: null,
    memory: { kind: "fact", key: "notice_period_days", default: true, sensitive: false } },
  { ref: "e7", label: "I agree to the privacy notice", role: "checkbox", options: [], outcome: "user_only", reason: "a declaration", proposed: null }] } };
const review = { ...base, phase: "review", interrupt: { kind: "approve_submit", task_id: "t", nonce: "n1", submit_label: "Submit application",
  filled: [{ ref: "e5", label: "Full Name", value: "Demo Candidate", source: "profile" },
           { ref: "e8", label: "Why us?", value: "I built REST APIs.", source: "generated:confirmed" }],
  resume: { label: "Backend resume v1", file: "cv.pdf" }, empty: [], uncertain: [] } };
const tick = async (w, ms = 1100) => { await w.__act(async () => { await new Promise((r) => w.setTimeout(r, ms)); }); };
const text = (w) => w.document.body.textContent;
const button = (w, label) => [...w.document.querySelectorAll("button")].find((b) => b.textContent.trim() === label);
const click = async (w, label) => { const b = button(w, label); if (!b) throw new Error(`no button ${label}: ${text(w)}`); await w.__act(async () => { b.click(); }); await tick(w, 50); };
const type = async (w, el, value) => {
  await w.__act(async () => {
    const set = Object.getOwnPropertyDescriptor(w.HTMLInputElement.prototype, "value").set;
    set.call(el, value); el.dispatchEvent(new w.Event("input", { bubbles: true }));
  });
};

// 1. Small while working: one line, blue, with a clock; no question, no submit button.
{
  const t = world([{ ...base, phase: "working" }]);
  await t.w.__mount(t.w.document.getElementById("root")); await tick(t.w, 50);
  const pill = t.w.document.querySelector(".pill");
  check("working: a one-line pill", pill && !t.w.document.querySelector(".panel"), text(t.w));
  check("working: blue", pill?.dataset.tone === "work", pill?.dataset.tone);
  check("working: says what it does", text(t.w).includes("Filling the form"), text(t.w));
  check("working: shows the time on the step", pill?.querySelector("time")?.textContent === "0:25", pill?.querySelector("time")?.textContent);
  check("working: the window is sized to the pill", t.fits.length > 0, JSON.stringify(t.fits));
  check("the island is a drag region", pill?.classList.contains("pywebview-drag-region"));
}

// 2. Opens by itself when it needs an answer; one question at a time; remember box; closes when work goes on.
{
  const t = world([{ ...base, phase: "working" }, ask, { ...base, phase: "working" }]);
  await t.w.__mount(t.w.document.getElementById("root")); await tick(t.w, 50);
  t.advance(); await tick(t.w);
  const head = t.w.document.querySelector(".state");
  check("ask: opened by itself", t.w.document.querySelector(".panel"), text(t.w));
  check("ask: yellow", head?.dataset.tone === "you", head?.dataset.tone);
  check("ask: one question at a time", text(t.w).includes("Question 1 of 2") && !text(t.w).includes("privacy notice"), text(t.w));
  check("ask: remember box, ticked by default", t.w.document.querySelector(".keep input")?.checked === true);
  await type(t.w, t.w.document.querySelector("#a-e6"), "60 days");
  await click(t.w, "Next");
  check("ask: second question says to take control", text(t.w).includes("I agree to the privacy notice") && text(t.w).includes("Take control"), text(t.w));
  check("ask: nothing sent before the last question", t.sent.length === 0, JSON.stringify(t.sent));
  await click(t.w, "Continue");
  const reply = t.sent.at(-1);
  check("ask: answers and the remember choice are sent together", reply?.url === "/api/auto/reply" && reply.body.answers.e6 === "60 days" && reply.body.remember.includes("e6"), JSON.stringify(reply));
  await tick(t.w);
  check("ask: closes again when work goes on", t.w.document.querySelector(".pill") && !t.w.document.querySelector(".panel"), text(t.w));
}

// 3. Take control: shrinks to "You have control" with Resume; Resume sends resume.
{
  const t = world([ask, { ...ask, control: true }, { ...base, phase: "working" }]);
  await t.w.__mount(t.w.document.getElementById("root")); await tick(t.w, 50);
  await click(t.w, "Take control");
  check("take control: asks the app", t.sent.at(-1)?.url === "/api/auto/control" && t.sent.at(-1)?.body.action === "take", JSON.stringify(t.sent));
  check("take control: shrinks to You have control", text(t.w).includes("You have control") && t.w.document.querySelector(".pill") && !t.w.document.querySelector(".panel"), text(t.w));
  check("take control: a Resume button", !!button(t.w, "Resume"), text(t.w));
  await click(t.w, "Resume");
  check("resume: asks the app to carry on", t.sent.at(-1)?.body.action === "resume", JSON.stringify(t.sent.at(-1)));
}

// 4. Review: every value, drafts editable, nothing sent until the submit button; an edit is typed in first.
{
  const t = world([review, { ...base, phase: "working" }]);
  await t.w.__mount(t.w.document.getElementById("root")); await tick(t.w, 50);
  check("review: opened by itself", t.w.document.querySelector(".panel"), text(t.w));
  check("review: every value and the resume", text(t.w).includes("Demo Candidate") && text(t.w).includes("cv.pdf"), text(t.w));
  check("review: nothing sent yet", t.sent.length === 0);
  const area = t.w.document.querySelector("textarea");
  check("review: a drafted answer is editable", area?.value === "I built REST APIs.", area?.value);
  await t.w.__act(async () => {
    Object.getOwnPropertyDescriptor(t.w.HTMLTextAreaElement.prototype, "value").set.call(area, "I build payment services.");
    area.dispatchEvent(new t.w.Event("input", { bubbles: true }));
  });
  check("review: after an edit there is no submit button", !button(t.w, "Submit application") && !!button(t.w, "Type my changes"), text(t.w));
  await click(t.w, "Type my changes");
  check("review: the edit is sent to be typed in, not an approval", t.sent.at(-1)?.body.edits?.e8 === "I build payment services." && t.sent.at(-1)?.body.approve === undefined, JSON.stringify(t.sent.at(-1)));
}
{
  const t = world([review, { ...base, phase: "done", message: "Submitted. The page confirmed it." }]);
  await t.w.__mount(t.w.document.getElementById("root")); await tick(t.w, 50);
  await click(t.w, "Submit application");
  check("review: the submit button approves", t.sent.at(-1)?.body.approve === true, JSON.stringify(t.sent));
  await tick(t.w);
  const head = t.w.document.querySelector(".state");
  check("done: green and open", head?.dataset.tone === "done" && text(t.w).includes("Submitted"), text(t.w));
}

// 5. Stopped is red; the practice job is not in the island; the island closes when the app is gone.
{
  const t = world([{ ...base, phase: "failed", message: "The job page couldn't be read." }]);
  await t.w.__mount(t.w.document.getElementById("root")); await tick(t.w, 50);
  check("failed: red", t.w.document.querySelector(".state")?.dataset.tone === "bad", text(t.w));
  check("no practice job in the island", !/practice/i.test(text(t.w)), text(t.w));
  t.goDown(); await tick(t.w, 9000);
  check("the island closes when the app is gone", t.quit >= 1, t.quit);
}

// 6. Take control at any time: from the one-line island while working; it says it notes clicks.
{
  const t = world([{ ...base, phase: "working" }, { ...base, phase: "working", control: true },
    { ...base, phase: "ask", control: true, interrupt: { kind: "needs_input", task_id: "t", paused: true, questions: [] } }]);
  await t.w.__mount(t.w.document.getElementById("root")); await tick(t.w, 50);
  check("working: Take control on the one-line island", !!button(t.w, "Take control"), text(t.w));
  await click(t.w, "Take control");
  check("working: take control asks the app", t.sent.at(-1)?.body.action === "take", JSON.stringify(t.sent));
  check("working: says it stops after this action", text(t.w).includes("Stopping after this action"), text(t.w));
  t.advance(); await tick(t.w);
  const pill = t.w.document.querySelector(".pill");
  check("paused: You have control, small", text(t.w).includes("You have control") && pill && !t.w.document.querySelector(".panel"), text(t.w));
  check("paused: tells the user that clicks are noted", text(t.w).includes("noting clicks") && /never what you type/.test(pill?.title ?? ""), pill?.title);
  check("paused: Resume, and no question form", !!button(t.w, "Resume") && !t.w.document.querySelector("select,textarea,input[type=text]"), text(t.w));
}

// 7. What was learned is shown in plain words with Keep and Forget; an offer reads plainly; notes are shown.
{
  const learned = { ...base, phase: "ask", interrupt: { kind: "needs_input", task_id: "t", questions: [],
    notes: ["I did what I learned on jobs.example: answer the qualification dropdown."],
    learned_skill: { id: 3, name: "q", purpose: "p", host: "jobs.example", decided: false, procedure: { steps: [] },
      plain: ["Choose \u201cB.Tech\u201d in \u201cHighest qualification\u201d"] } } };
  const t = world([learned, { ...base, phase: "working" }]);
  await t.w.__mount(t.w.document.getElementById("root")); await tick(t.w, 50);
  check("learned: the steps in plain words", text(t.w).includes("I learned these steps on jobs.example") && text(t.w).includes("Choose \u201cB.Tech\u201d"), text(t.w));
  check("learned: says what a skill never does", text(t.w).includes("never submit, sign in or tick a declaration"), text(t.w));
  check("notes: what the agent did by itself is shown", text(t.w).includes("I did what I learned on jobs.example"), text(t.w));
  await click(t.w, "Keep");
  check("learned: Keep is sent", t.sent.at(-1)?.body.confirm_skill === true, JSON.stringify(t.sent.at(-1)));
}
{
  const offer = { ...ask, interrupt: { ...ask.interrupt, questions: [{ ref: "", key: "use_skill:3", label: "I learned this last time. Do it?",
    role: "", options: ["yes", "no"], outcome: "use_skill", reason: "On jobs.example you did this: Choose B.Tech.", proposed: null }] } };
  const t = world([offer]);
  await t.w.__mount(t.w.document.getElementById("root")); await tick(t.w, 50);
  const opts = [...t.w.document.querySelectorAll("[role=radio]")].map((o) => o.textContent);
  check("offer: plain choices, one tap each", opts.includes("Yes, do it") && opts.includes("No, I'll do it myself"), opts.join("|"));
  check("offer: says what it would do", text(t.w).includes("On jobs.example you did this"), text(t.w));
}

{
  const q = { ref: "e1", key: "k", label: "This is a 5 day work from office. Would that be comfortable for you?\u2731", role: "textbox", options: [], outcome: "needs_user",
    reason: "this box only takes a number", tell: true, proposed: null };
  const t = world([{ ...ask, interrupt: { ...ask.interrupt, questions: [q] } }]);
  await t.w.__mount(t.w.document.getElementById("root")); await tick(t.w, 50);
  check("yes or no: one tap for a typed answer", [...t.w.document.querySelectorAll(".yesno button")].map((b) => b.textContent).join() === "Yes,No");
  check("asked again: says why", text(t.w).includes("this box only takes a number"));
  check("the form's star is not part of the question", !text(t.w).includes("\u2731"));
}

// 8. A personal answer is said once and remembered; it goes in the reply's "declared" part, and so does what to remember.
{
  const mem = { kind: "fact", key: "gender", default: true, sensitive: true };
  const mine = [{ ref: "g1", label: "I identify my gender as:", role: "combobox", options: ["Male", "Female"], outcome: "user_only", kind: "personal", reason: "A personal question", proposed: null, memory: mem },
    { ref: "g2", label: "My veteran status is:", role: "combobox", options: ["Yes", "No", "I don't wish to answer"], outcome: "user_only", kind: "personal", reason: "A personal question", proposed: null, memory: { ...mem, key: "veteran" } }];
  const t = world([{ ...ask, interrupt: { ...ask.interrupt, questions: mine } }, { ...base, phase: "working" }]);
  await t.w.__mount(t.w.document.getElementById("root")); await tick(t.w, 50);
  check("personal: both on one screen", text(t.w).includes("gender") && text(t.w).includes("veteran"), text(t.w));
  check("personal: remembered unless unticked, on this computer", t.w.document.querySelector(".keep input")?.checked === true && text(t.w).includes("on this computer"), text(t.w));
  await click(t.w, "Male"); await click(t.w, "No"); await click(t.w, "Continue");
  const r = t.sent.at(-1)?.body;
  check("personal: sent as the user's own words, with what to remember", r?.declared.g1 === "Male" && r?.declared.g2 === "No" && r?.remember.join() === "g1,g2", JSON.stringify(r));
}

// 9. The review: what to look at comes first, any value can be changed there, and what pressing send agrees to is said in full.
{
  const full = { ...review, interrupt: { ...review.interrupt, filled: [
    { ref: "e5", label: "Full Name", value: "Demo Candidate", source: "profile", role: "textbox", options: [] },
    { ref: "e9", label: "Rate your Java", value: "Advanced", source: "picked: Built APIs", role: "combobox", options: ["Basic", "Intermediate", "Advanced", "Expert"], check: "I picked this from your resume: Built APIs" }],
    agree: [{ label: "I agree to the processing of my personal data.", value: "true", done: false }] } };
  const t = world([full, { ...base, phase: "working" }]);
  await t.w.__mount(t.w.document.getElementById("root")); await tick(t.w, 50);
  check("review: what the app picked comes first, with its reason", text(t.w).indexOf("Rate your Java") < text(t.w).indexOf("Full Name") && text(t.w).includes("I picked this from your resume"), text(t.w));
  check("review: says word for word what sending agrees to", text(t.w).includes("Sending also agrees to this") && text(t.w).includes("I agree to the processing of my personal data."), text(t.w));
  check("review: the button says so too", !!button(t.w, "Agree and send") && !button(t.w, "Submit application"), text(t.w));
  await click(t.w, "Change");
  const list = t.w.document.querySelector("select");
  check("review: a value is changed by choosing from the form's own list", list?.value === "Advanced" && list.options.length === 5, list?.outerHTML);
  await t.w.__act(async () => { list.value = "Expert"; list.dispatchEvent(new t.w.Event("change", { bubbles: true })); });
  await click(t.w, "Type my changes");
  check("review: the change goes on the form before anything is sent", t.sent.at(-1)?.body.edits?.e9 === "Expert" && t.sent.at(-1)?.body.approve === undefined, JSON.stringify(t.sent.at(-1)));
}

// 10. What the app remembers can be opened from the island, changed, and forgotten (with a second press).
{
  const t = world([{ ...base, phase: "idle", steps: [], job: null }]);
  await t.w.__mount(t.w.document.getElementById("root")); await tick(t.w, 50);
  await click(t.w, "▾");
  await click(t.w, "What I remember about you");
  check("memory: the island opens the page", t.sent.at(-1)?.url === "/api/open" && t.sent.at(-1)?.body.to === "/?page=memory", JSON.stringify(t.sent));
}
{
  const memory = {
    facts: [{ key: "current_ctc", name: "Current pay", value: "7 LPA", where: "You said it on a form", since: "2026-12-24T02:16:00", personal: false, used: true, before: [{ value: "6 LPA", until: "2026-12-24T02:16:00" }] }],
    answers: [{ id: 5, question: "are you open to night shifts", answer: "No", company: "Acme", used: 2, since: "2026-12-24T02:16:00", by_app: false, before: [] }],
    projects: [{ id: 9, title: "shop", description: "Order service", skills: ["Java", "Kafka"], url: "https://github.com/asha/shop" }], github: { user: "asha", read_at: "2026-12-24T02:16:00", problem: "" } };
  memory.facts.push({ key: "github_url", name: "GitHub", value: "https://github.com/asha", where: "You set it", since: "2026-12-24T02:16:00", personal: false, used: true, before: [] });
  const t = world([{ ...base, phase: "idle", memory }]);
  await t.w.__mount(t.w.document.getElementById("root"), "memory"); await tick(t.w, 50);
  check("memory: shows the value, where it came from and what it was before", ["Current pay", "7 LPA", "You said it on a form", "6 LPA", "Are you open to night shifts", "Used 2 times since"].every((x) => text(t.w).includes(x)), text(t.w));
  await click(t.w, "Change");
  await type(t.w, t.w.document.querySelector(".memory li input"), "8 LPA");
  await click(t.w, "Save");
  check("memory: a change is saved", t.sent.at(-1)?.url === "/api/memory/facts/current_ctc" && t.sent.at(-1)?.body.value === "8 LPA", JSON.stringify(t.sent));
  check("memory: shows what was read on GitHub", ["Your projects on GitHub", "shop", "Java, Kafka", "Order service", "Read on"].every((x) => text(t.w).includes(x)), text(t.w));
  await click(t.w, "Read again now");
  check("memory: GitHub is read again when asked", t.sent.at(-1)?.url === "/api/memory/github", JSON.stringify(t.sent));
  t.sent.length = 1;
  const forget = () => t.w.__act(async () => { [...t.w.document.querySelectorAll(".memory li")].at(-1).querySelector("button:last-child").click(); });
  await forget(); await tick(t.w, 50);
  check("memory: forgetting asks once", t.sent.length === 1 && text(t.w).includes("Forget it for good?"), JSON.stringify(t.sent));
  await forget(); await tick(t.w, 50);
  check("memory: then it is gone", t.sent.at(-1)?.method === "DELETE" && t.sent.at(-1)?.url === "/api/memory/answers/5", JSON.stringify(t.sent));
}

// The next form is filled in the other browser meanwhile: one line says so, only while the user is looking at this one.
{
  const next = (ready) => ({ title: "Java Developer", company: "Beta", ready });
  const filling = { title: "Java Developer", company: "Acme", n: 1, of: 3 };
  const t = world([{ ...review, filling, next: next(false) }, { ...review, filling, next: next(true) }, { ...base, phase: "working", filling, next: next(true) }]);
  await t.w.__mount(t.w.document.getElementById("root")); await tick(t.w, 50);
  check("next: being filled", text(t.w).includes("Next: Beta, being filled now"), text(t.w));
  t.advance(); await tick(t.w);
  check("next: ready", text(t.w).includes("Next: Beta, ready"), text(t.w));
  t.advance(); await tick(t.w);
  check("next: not while this one is worked on", !text(t.w).includes("Next:"), text(t.w));
}

// 11. A form that has to be finished in the user's own Chrome: how to put the helper in, once, and then only what is going on there.
{
  const reason = "This site takes no application from the browser I work in, so you send it from your own Chrome";
  const there = (own) => ({ ...base, phase: "ask", own, interrupt: { kind: "needs_input", task_id: "t", questions: [
    { ref: "own_chrome", key: "own_chrome", label: "Finish it in your own Chrome", role: "note", options: [], outcome: "needs_user", reason, proposed: null }] } });
  const folder = "C:\\Users\\me\\job-applier\\chrome-extension";
  const t = world([there({ ready: false, folder, stage: "setup" }), there({ ready: true, folder, stage: "opening" }), there({ ready: true, folder, stage: "filled", filled: 13, missing: ["Current location"] }),
    there({ ready: true, folder, or_here: true, stage: "refused", said: "There was an error verifying your application. Please try again.", filled: 13 }), { ...base, phase: "done", message: "Sent to Acme" }]);
  await t.w.__mount(t.w.document.getElementById("root")); await tick(t.w, 50);
  const head = () => t.w.document.querySelector("header, .head, .pill")?.textContent ?? "";
  check("own Chrome: says what to do and why", ["Set up your Chrome", "takes no application", "chrome://extensions", "Developer mode", "Load unpacked", folder, "never presses Submit"].every((x) => text(t.w).includes(x)), text(t.w));
  check("own Chrome: no box to type in, and no taking control of the wrong browser", !t.w.document.querySelector("input, textarea, select") && !button(t.w, "Take control") && !!button(t.w, "Leave this form"), text(t.w));
  t.advance(); await tick(t.w);
  check("own Chrome: goes on by itself when the helper is there", text(t.w).includes("Opening your Chrome") && !text(t.w).includes("Load unpacked"), text(t.w));
  t.advance(); await tick(t.w);
  check("own Chrome: says what is in and what is missing", ["Press Submit in Chrome", "13 answers", "Fill these yourself there: Current location"].every((x) => text(t.w).includes(x)), text(t.w));
  check("own Chrome: no way from the app where the site refuses that", !button(t.w, "Send it from the app instead"), text(t.w));
  await click(t.w, "Open it again");
  check("own Chrome: opens the page again", t.sent.at(-1)?.url === "/api/auto/own" && t.sent.at(-1)?.body.action === "open", JSON.stringify(t.sent));
  check("own Chrome: the site's own words when it refuses", ["Try once more", "There was an error verifying your application"].every((x) => text(t.w).includes(x)), text(t.w));
  check("own Chrome: where both ways are open, the other one is offered", !!button(t.w, "Send it from the app instead"), text(t.w));
  await click(t.w, "It went through");
  check("own Chrome: the user can say that it arrived", t.sent.at(-1)?.body.action === "sent" && text(t.w).includes("Sent to Acme"), text(t.w));
}

// The list of jobs, after the app found more companies in the background.
{
  const found = { at: 1, looked_at: 17800, boards: 125, failed: 0, jobs: [{ id: 5, title: "Java Developer", company: "Beta", location: "Pune", url: "https://jobs.example/5", score: 80, have: ["Java"], missing: [], years: "" }] };
  const t = world([{ ...base, phase: "found", message: "1 job fits you", found, more: 37 }]);
  await t.w.__mount(t.w.document.getElementById("root")); await tick(t.w, 50);
  check("found: says that more companies are known now", text(t.w).includes("37 more companies with jobs in your cities"), text(t.w));
  await click(t.w, "Look again");
  check("found: looks again with them", t.sent.at(-1)?.url === "/api/auto/find", JSON.stringify(t.sent));
  check("found: nothing about the helper when it is there", !text(t.w).includes("Put my helper"), text(t.w));
  const folder = "C:\\Users\\asha\\applier\\chrome-extension";
  const u = world([{ ...base, phase: "found", message: "1 job fits you", found, helper: folder }]);
  await u.w.__mount(u.w.document.getElementById("root")); await tick(u.w, 50);
  check("found: the helper can be set up before the first form", ["Put my helper into your Chrome", "Load unpacked", folder].every((x) => text(u.w).includes(x)), text(u.w));
}

for (const r of results) console.log(`${r.ok ? "ok  " : "FAIL"} ${r.name}${r.ok ? "" : `: ${r.detail}`}`);
process.exit(results.every((r) => r.ok) ? 0 : 1);
