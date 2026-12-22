// Loads the harness before the page's own scripts (as Playwright's --init-script does),
// runs the page, then prints the latest control inventory as JSON. Usage:
//   node controls_check.cjs <page.html> <aja-harness.js>
// jsdom runs real JavaScript but is not a browser: layout, focus and navigation are absent.
const { JSDOM } = require("jsdom");
const fs = require("fs");
const html = fs.readFileSync(process.argv[2], "utf8");
const harness = fs.readFileSync(process.argv[3], "utf8");
let latest = null;
new JSDOM(html, {
  runScripts: "dangerously",
  url: "http://127.0.0.1:8765/apply",
  beforeParse(window) {
    window.console.info = (m) => {
      const i = String(m).indexOf("[AJA-FIELDS] ");
      if (i >= 0) latest = JSON.parse(String(m).slice(i + 13));
    };
    const native = window.EventTarget.prototype.addEventListener;
    window.eval(harness);
    // jsdom's own selector engine (nwsapi) adds a document mouseover listener that no
    // browser has; it goes past the harness so it doesn't colour every result.
    const recorded = window.EventTarget.prototype.addEventListener;
    window.EventTarget.prototype.addEventListener = function (type, fn, opts) {
      const own = typeof fn === "function" && /Snapshot\.HOVER/.test(String(fn));
      return (own ? native : recorded).call(this, type, fn, opts);
    };
  },
});
setTimeout(() => { process.stdout.write(JSON.stringify(latest && latest.controls)); process.exit(0); }, 900);
