// Loads the harness before the page's scripts (as --init-script does), optionally arms the send
// barrier with a trusted ScrollLock key press (what the agent does through Playwright), presses #c,
// waits, and prints what was sent and what the harness blocked. Usage:
//   node barrier_check.cjs <page.html> <aja-harness.js> <arm: 0|1>
// jsdom runs real JavaScript but is not a browser: no layout, so CSS transitions never end.
const { JSDOM } = require("jsdom");
const { fireAnEvent } = require("jsdom/lib/jsdom/living/helpers/events.js");
const idl = require("jsdom/lib/jsdom/living/generated/utils.js");
const KeyboardEvent = require("jsdom/lib/jsdom/living/generated/KeyboardEvent.js");
const fs = require("fs");
const [page, harnessFile, arm] = process.argv.slice(2);
// A blocked fetch rejects, as a network failure would; a page that doesn't catch it only logs.
process.on("unhandledRejection", () => {});
const sent = [], blocked = [], barrier = [];
const dom = new JSDOM(fs.readFileSync(page, "utf8"), {
  runScripts: "dangerously", url: "http://127.0.0.1:8765/apply",
  beforeParse(w) {
    // What "sending" means here: these stand in for the browser's own network calls, and the
    // harness wraps them like it wraps the real ones.
    w.HTMLFormElement.prototype.submit = function () { sent.push("form.submit()"); };
    w.HTMLFormElement.prototype.requestSubmit = function () {
      const e = new w.Event("submit", { bubbles: true, cancelable: true });
      if (this.dispatchEvent(e)) sent.push("form.requestSubmit()");
    };
    w.fetch = (url, init) => { sent.push("fetch " + ((init && init.method) || "GET")); return Promise.resolve(); };
    w.XMLHttpRequest.prototype.send = function () { sent.push("xhr"); };
    w.navigator.sendBeacon = () => { sent.push("beacon"); return true; };
    w.console.info = (m) => {
      const s = String(m);
      if (s.startsWith("[AJA-BLOCKED] ")) blocked.push(JSON.parse(s.slice(14)).how);
      if (s.startsWith("[AJA-BARRIER] ")) barrier.push(JSON.parse(s.slice(14)).armed);
    };
    w.eval(fs.readFileSync(harnessFile, "utf8"));
    // After the harness, so it sees only what got past the barrier: a submit nobody stopped.
    w.addEventListener("submit", (e) => { if (!e.defaultPrevented) { sent.push("submit event"); e.preventDefault(); } });
  },
});
setTimeout(() => {
  const w = dom.window;
  if (arm === "1") fireAnEvent("keydown", idl.implForWrapper(w.document.body), KeyboardEvent, { key: "ScrollLock", bubbles: true });
  // A page script trying to release (or arm) the barrier itself: its events are untrusted.
  if (arm === "fake-release") {
    fireAnEvent("keydown", idl.implForWrapper(w.document.body), KeyboardEvent, { key: "ScrollLock", bubbles: true });
    w.eval('document.body.dispatchEvent(new KeyboardEvent("keydown", {key: "Pause", bubbles: true}))');
  }
  if (arm === "fake-arm") w.eval('document.body.dispatchEvent(new KeyboardEvent("keydown", {key: "ScrollLock", bubbles: true}))');
  w.document.getElementById("c").click();
  setTimeout(() => { process.stdout.write(JSON.stringify({ sent, blocked, barrier })); process.exit(0); }, 400);
}, 100);
