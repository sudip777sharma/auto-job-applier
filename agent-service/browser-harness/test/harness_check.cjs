const { JSDOM } = require("jsdom");
const fs = require("fs");
const html = fs.readFileSync(process.argv[2], "utf8");
const script = fs.readFileSync(process.argv[3], "utf8");
const lines = [];
const dom = new JSDOM(html, { runScripts: "outside-only", url: "http://127.0.0.1:8765/job-application.html" });
dom.window.console.info = (m) => lines.push(m);
dom.window.eval(script);
const d = dom.window.document;
setTimeout(() => {
  const pw = d.createElement("input"); pw.type = "password"; pw.id = "pw"; d.body.appendChild(pw);
  pw.value = "hunter2"; pw.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  const name = d.getElementById("name"); name.value = "Secret Name"; name.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  const loc = d.getElementById("location"); loc.value = "Pune"; loc.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  const java = d.getElementById("java"); java.checked = true; java.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  d.querySelector("button").dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  setTimeout(() => { console.log(JSON.stringify(lines)); process.exit(0); }, 600);
}, 50);
