// Puts a form that the app prepared into this page, says what to look at, and leaves Submit to the user.
//
// It does nothing on a page that the app has no form waiting for. It never presses a button that sends, never touches a
// captcha, a password or a code, and never ticks a statement the user has to agree to: those are listed for the user.
(async () => {
  if (window.top !== window) return;
  // A job's form and its thank-you page only. On Greenhouse the form is on the job's own page.
  if (!/\/(apply|application|thanks|confirmation)\/?$|\/jobs\/\d+|\/embed\/job_app/.test(location.pathname)) return;

  const wait = (ms) => new Promise((done) => setTimeout(done, ms));
  const until = async (test, ms, step = 150) => {
    for (const end = Date.now() + ms; ;) { const got = test(); if (got || Date.now() > end) return got; await wait(step); }
  };
  const say = (what, body) => new Promise((done) => {
    try { chrome.runtime.sendMessage({ what, body }, (r) => done(chrome.runtime.lastError ? { error: chrome.runtime.lastError.message } : r || {})); }
    catch (e) { done({ error: String(e) }); } // the extension was updated under this page
  });
  const plain = (s) => String(s ?? "").toLowerCase().replace(/[^\p{L}\p{N}+]+/gu, " ").trim();
  const shown = (el) => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== "hidden";
  const text = () => (document.body?.innerText || "").slice(0, 20000);

  // ------------------------------------------------------------------ one box

  const labelOf = (el) => (el.labels?.[0]?.innerText || el.getAttribute("aria-label")
    || (el.getAttribute("aria-labelledby") || "").split(/\s+/).map((id) => document.getElementById(id)?.innerText || "").join(" ")).trim();

  const put = (el, value, events = ["input", "change"]) => {
    const kind = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement : el instanceof HTMLSelectElement ? HTMLSelectElement : HTMLInputElement;
    Object.getOwnPropertyDescriptor(kind.prototype, "value").set.call(el, value); // the way React and jQuery pages notice it
    for (const type of events) el.dispatchEvent(new Event(type, { bubbles: true }));
  };

  const find = (box) => {
    const tag = { select: "select", area: "textarea" }[box.t] || "input";
    let all = [...document.querySelectorAll(tag)].filter((el) => el.type !== "file" && el.type !== "hidden");
    if (box.t === "check" || box.t === "radio") all = all.filter((el) => el.type === (box.t === "check" ? "checkbox" : "radio"));
    const named = box.n ? all.filter((el) => el.name === box.n) : [];
    if (box.t === "check" || box.t === "radio") return named.find((el) => el.value === box.v) || (named.length === 1 ? named[0] : null);
    if (named.length) return named[box.k || 0] || null;
    const byId = box.i ? document.getElementById(box.i) : null;
    if (byId && all.includes(byId)) return byId;
    const same = all.filter((el) => plain(labelOf(el)) && plain(labelOf(el)) === plain(box.l));
    return same.length === 1 ? same[0] : null;
  };

  // A list made by the page itself (Greenhouse's are the library react-select): a box to search in, inside a frame that shows
  // what was chosen. Its choices exist only while it is open. A key opens it, also when this window isn't in front. Greenhouse
  // opens and closes its lists when the key comes up again, so a press is always both.
  const frameOf = (el) => el.closest('[class*="__control"],[class*="-control"]');
  const chosen = (el) => [...(frameOf(el)?.querySelectorAll('[class*="single-value"],[class*="singleValue"],[class*="multi-value__label"]') || [])].map((x) => plain(x.textContent));
  const key = (el, name, code = name) => { for (const type of ["keydown", "keyup"]) el.dispatchEvent(new KeyboardEvent(type, { key: name, code, bubbles: true, cancelable: true })); };
  const listOf = (el) => document.getElementById(el.getAttribute("aria-controls") || "") || frameOf(el)?.parentElement?.querySelector("[role=listbox]") || null;
  // The country of a phone number: chosen it says "+91", in the list "India +91". The flag is the same in both.
  const flagOf = (node) => [...(node?.querySelector('[class*="iti__flag"]')?.classList || [])].map((c) => /^iti__([a-z]{2})$/.exec(c)?.[1]).find(Boolean) || "";
  const has = (el, one, flag) => (flag ? flagOf(frameOf(el)) === flag : chosen(el).includes(plain(one)));
  const pick = async (el, wanted, flag) => {
    if (!frameOf(el)) return false;
    for (const one of wanted) {
      if (has(el, one, flag)) continue;
      const find = () => [...(listOf(el)?.querySelectorAll("[role=option]") || [])].find((o) => (flag && flagOf(o) ? flagOf(o) === flag : plain(o.textContent) === plain(one)));
      let hit = null;
      for (const typed of ["", one, one.split(",")[0]]) { // the whole list first; one that asks a server needs the words
        if (typed) { put(el, typed, ["input"]); if (!listOf(el)) key(el, "a", "KeyA"); } // the key only opens the list; what is searched for is in the box
        else if (!listOf(el)) key(el, "ArrowDown");
        hit = await until(find, typed ? 5000 : 700, 80);
        if (hit) break;
      }
      if (!hit) { put(el, "", ["input"]); key(el, "Escape"); return false; }
      hit.click();
      await until(() => has(el, one, flag), 5000, 50); // a place is looked up once more before it is shown
    }
    if (listOf(el)) key(el, "Escape"); // "Select all that apply" stays open
    return wanted.every((one) => has(el, one, flag));
  };

  // A page that its server has drawn already takes nothing until its own script runs. Its lists tell when: they open then.
  const awake = async () => {
    const el = [...document.querySelectorAll("input[role=combobox]")].find(frameOf);
    if (!el) return;
    await until(() => { if (!listOf(el)) key(el, "ArrowDown"); return listOf(el); }, 20000, 250);
    key(el, "Escape");
  };

  // A city that has to be chosen from what the site suggests (Lever).
  const city = async (el, wanted) => {
    const list = () => [...document.querySelectorAll(".dropdown-location")].filter(shown);
    const first = plain(wanted.split(",")[0]);
    let hit = null;
    for (const words of new Set([wanted, wanted.split(",")[0]])) {
      put(el, words, ["input"]);
      el.dispatchEvent(new KeyboardEvent("keydown", { key: "a", bubbles: true })); // the page searches on a key, not on input
      if (words !== wanted) await wait(700); // its search starts half a second later, and "nothing found" from before still stands there
      await until(() => list().length || shown(document.querySelector(".dropdown-no-results")), 6000);
      hit = list().find((x) => plain(x.textContent) === plain(wanted)) || list().find((x) => plain(x.textContent.split(",")[0]) === first);
      if (hit) break;
    }
    if (!hit) return false;
    hit.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true }));
    return !!(await until(() => plain(el.value).startsWith(first) && !list().length, 1500));
  };

  // A phone box writes the same number its own way: "9000000001" becomes "90000 00001".
  const sameNumber = (a, b) => { const [x, y] = [a, b].map((v) => v.replace(/\D/g, "")); return x.length > 5 && y.length > 5 && (x.endsWith(y) || y.endsWith(x)); };
  const holds = (box, el) => {
    if (box.t === "pick") return box.v.every((x) => has(el, x, box.f));
    if (box.t === "check" || box.t === "radio") return el.checked;
    if (box.t === "city") return plain(el.value).startsWith(plain(box.v.split(",")[0]));
    return el.value === box.v || (el.type === "tel" && sameNumber(el.value, box.v));
  };

  const fillOne = async (box) => {
    const el = find(box);
    if (!el || el.disabled) return false;
    if (holds(box, el)) return true;
    if (box.t === "check" || box.t === "radio") el.click();
    else if (box.t === "city") return city(el, box.v);
    else if (box.t === "pick") return pick(el, box.v, box.f);
    else if (box.t === "select") {
      const option = [...el.options].find((o) => o.value === box.v) || [...el.options].find((o) => plain(o.text) === plain(box.x));
      if (!option) return false;
      put(el, option.value);
      return el.value === option.value;
    } else put(el, box.v);
    return holds(box, el);
  };

  // ------------------------------------------------------------------ the resume

  // "yes", "no", or "stuck": Greenhouse's upload never comes back when the line breaks for a moment, and only loading the page
  // again helps then.
  const attach = async (resume) => {
    const words = (el) => [el.name, el.id, labelOf(el), el.closest("[role=group],fieldset,li")?.innerText || ""].join(" ").replace(/[_-]/g, " ");
    const box = () => { // never the box of another document, also when it is the only one left
      const files = [...document.querySelectorAll("input[type=file]")];
      return files.find((x) => /\b(resume|cv)\b/i.test(words(x))) || (files.length === 1 && !/\b(cover(ing)? letter|transcripts?|certificates?|photo|picture|portfolio|references?|other|additional|supporting)\b/i.test(words(files[0])) ? files[0] : null);
    };
    let el = box(), area = el?.closest("[role=group],fieldset,li") || el?.parentElement;
    const says = () => { // the resume's own part of the page says that it has the file, maybe in capitals
      const part = area?.isConnected ? area.innerText : [...document.querySelectorAll("[role=group]")].filter((g) => /\b(resume|cv)\b/i.test(document.getElementById(g.getAttribute("aria-labelledby"))?.innerText || "")).map((g) => g.innerText).join(" ");
      return plain(part).includes(plain(resume.name));
    };
    if (says()) return "yes";
    const holds = () => !!el?.isConnected && el.files?.[0]?.name === resume.name;
    // Holding it is enough where the form itself sends what its boxes hold (Lever), and in a box that shows it. Greenhouse's page sends what it took.
    const enough = () => holds() && (el.offsetWidth > 20 || (!!el.name && el.form?.method === "post"));
    const moving = () => area?.querySelector("[role=progressbar]")?.getAttribute("aria-valuenow") ?? "";
    const over = () => performance.getEntriesByType("resource").filter((e) => /amazonaws\.com|\bs3\b|\/upload\b/.test(e.name.split("?")[0])).length; // uploads that came to an end, well or not
    const bytes = Uint8Array.from(atob(resume.data), (c) => c.charCodeAt(0));
    for (let go = 0; go < 6 && !says(); go++) { // a page's uploader can be ready later than its form, and then takes nothing
      if (!(el = box())) break;
      area = el.closest("[role=group],fieldset,li") || el.parentElement;
      const before = area.innerHTML, ended = over(), carrier = new DataTransfer();
      carrier.items.add(new File([bytes], resume.name, { type: resume.type }));
      el.files = carrier.files;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      await until(says, 1300);
      if (says() || (el.isConnected && area.innerHTML === before)) continue; // it is there, or nothing happened: once more
      if (holds()) { await until(says, 2500); break; } // it stays in its box, as on any plain form
      for (let last = "", since = Date.now(); !says() && !box() && Date.now() - since < 12000; await wait(200)) { // on its way up
        if (moving() !== last) { last = moving(); since = Date.now(); }
        if (over() > ended) { await until(says, 1500); break; } // the line is done with it: what the page doesn't say now, it never will
      }
      if (!says() && !box()) return "stuck";
    }
    const reading = () => shown(document.querySelector(".resume-upload-working"));
    if (document.querySelector(".resume-upload-working") && await until(reading, 1200)) await until(() => !reading(), 20000);
    return says() || enough() ? "yes" : "no";
  };

  // What the user corrected or filled in here, so that the next form has it. Never a password, a code, a file or a tick.
  const changes = (form) => {
    const out = [];
    for (const el of document.querySelectorAll("input, select, textarea")) {
      if (["file", "hidden", "submit", "button", "reset", "image", "password", "checkbox"].includes(el.type) || el.disabled || !(shown(el) || frameOf(el))) continue;
      if (el.type === "radio" && !el.checked) continue;
      const box = form.boxes.find((b) => find(b) === el);
      const area = el.closest("li, fieldset, [role=group], [role=radiogroup]");
      const label = (box?.l || (el.type === "radio" ? "" : labelOf(el)) || area?.querySelector("legend, [class*=label], label")?.innerText || "").replace(/[*\u2731]/g, "").trim();
      if (!label || /captcha|one-time-code|cc-|\bcode\b|password|\botp\b/i.test([label, el.name, el.id, el.autocomplete].join(" "))) continue;
      const parts = frameOf(el) ? [...frameOf(el).querySelectorAll('[class*="single-value"],[class*="singleValue"],[class*="multi-value__label"]')].map((x) => x.textContent.trim()) : null;
      const now = parts ? parts.join(", ") : el.type === "radio" ? labelOf(el) : el.tagName === "SELECT" ? el.selectedOptions[0]?.text || "" : el.value;
      if (!now.trim() || (box && plain(box.x || [].concat(box.v).join(", ")) === plain(now))) continue;
      out.push({ l: label.slice(0, 400), v: now.trim().slice(0, 2000) });
    }
    return out.slice(0, 40);
  };

  // ------------------------------------------------------------------ what the user sees

  let card;
  const show = ({ tone, title, lines = [], groups = [], again = null }) => {
    if (!card) {
      const host = document.createElement("div");
      host.style.cssText = "all:initial;position:fixed;top:16px;right:16px;z-index:2147483647";
      card = host.attachShadow({ mode: "closed" });
      document.documentElement.append(host);
    }
    const style = `<style>.c{width:304px;font:15px/1.45 "Segoe UI",system-ui,sans-serif;color:#171b3a;background:#fff;border:1px solid #aab1d3;box-shadow:0 6px 24px rgba(23,27,58,.18)}
      header{display:flex;gap:8px;justify-content:space-between;align-items:start;padding:11px 10px 11px 16px;font-weight:600;font-size:17px;background:var(--t);color:var(--i)}
      header button{all:unset;cursor:pointer;width:26px;height:26px;text-align:center;font-size:18px;line-height:26px} header button:focus-visible,.b button:focus-visible{outline:2px solid #28358f}
      .b{padding:10px 16px 14px;max-height:60vh;overflow:auto} p{margin:4px 0} h3{font-size:15px;margin:12px 0 4px} ul{margin:0;padding:0;list-style:none}
      li{padding:6px 0;border-top:1px solid #d3d8ea} li button{all:unset;cursor:pointer;color:#28358f;text-decoration:underline} .why{display:block;color:#5a6082;font-size:14px}
      .r{all:unset;box-sizing:border-box;cursor:pointer;border:1px solid #aab1d3;border-radius:4px;padding:7px 14px;margin-top:12px}</style>`;
    const tones = { you: ["#ffc23d", "#171b3a"], work: ["#28358f", "#fff"], done: ["#1d7a52", "#fff"], bad: ["#b3372b", "#fff"] }[tone];
    card.innerHTML = style;
    const make = (tag, words, cls) => { const el = document.createElement(tag); if (words) el.textContent = words; if (cls) el.className = cls; return el; };
    const box = make("section", "", "c"), head = make("header"), body = make("div", "", "b"), shut = make("button", "\u00d7");
    box.style.setProperty("--t", tones[0]); box.style.setProperty("--i", tones[1]);
    box.setAttribute("role", "status"); shut.setAttribute("aria-label", "Close"); shut.onclick = () => box.remove();
    head.append(make("span", title), shut); box.append(head, body);
    for (const line of lines) body.append(make("p", line));
    for (const { name, items } of groups.filter((g) => g.items.length)) {
      body.append(make("h3", name)); const list = make("ul"); body.append(list);
      for (const { label, why, el } of items) {
        const li = make("li"), b = make(el ? "button" : "span", label); li.append(b); if (why) li.append(make("span", why, "why"));
        if (el) b.onclick = () => { el.scrollIntoView({ block: "center" }); el.focus({ preventScroll: true }); };
        list.append(li);
      }
    }
    if (again) { const b = make("button", "Fill it again", "r"); b.onclick = again; body.append(b); }
    card.append(box);
  };

  // ------------------------------------------------------------------ the whole form

  const fill = async (form, asked) => {
    show({ tone: "work", title: "Filling this form", lines: ["Don't type yet. It takes a few seconds."] });
    await awake();
    // Lever reads the resume and writes what it finds into the boxes, so there the boxes come after it. Elsewhere it goes up meanwhile.
    const sending = form.resume ? attach(form.resume) : Promise.resolve("yes");
    if (document.querySelector(".resume-upload-working")) await sending;
    const open = new Set(form.boxes);
    for (let round = 0; round < 3 && open.size; round++) {
      for (const box of [...open]) if (await fillOne(box)) open.delete(box);
      await wait(400);
      // A page can write over a box a moment later. What isn't there any more is put in again.
      for (const box of form.boxes) { const el = find(box); if (el && !open.has(box) && !holds(box, el)) open.add(box); }
    }
    const went = await sending, resume = went === "yes";
    if (went === "stuck") { // nothing here is the user's own yet: load the page again and start over, twice at most
      const again = `aja-again:${location.pathname}`, times = Number(sessionStorage.getItem(again) || 0);
      if (times < 2) { sessionStorage.setItem(again, String(times + 1)); return location.reload(); }
    }
    const left = [...open].map((b) => ({ label: b.l || b.n, el: find(b), why: b.t === "check" || b.t === "radio" ? "" : `Should say: ${b.x || [].concat(b.v).join(", ")}` }));
    if (!resume) left.unshift({ label: "Your resume", why: went === "stuck" ? "Its upload got stuck. Load this page again, and I start over" : "Attach it yourself", el: null });
    const look = (form.look || []).map((x) => ({ label: x.l, why: x.why, el: form.boxes.map((b) => (plain(b.l) === plain(x.l) || (x.n && b.n === x.n) ? find(b) : null)).find(Boolean) || null }));
    const yours = (form.yours || []).map((label) => ({ label, el: [...document.querySelectorAll("input[type=checkbox]")].find((el) => plain(labelOf(el)) === plain(label)) || null }));
    show({
      tone: left.length ? "bad" : "you", title: left.length ? "Some boxes are yours to fill" : "Check it, then press Submit",
      lines: [...(asked ? [`The site said: ${asked}`] : []), `${form.boxes.length - open.size} answers${form.resume && resume ? " and your resume" : ""} went in. Nothing is sent until you press Submit on this page.`, "I remember what you change here for the next form."],
      groups: [{ name: "I couldn't fill these", items: left }, { name: "Look at these first", items: look }, { name: "Tick these yourself if you agree", items: yours }],
      again: () => void fill(form, ""),
    });
    // On Greenhouse the form is below the job's text: bring it into view, unless the user is reading somewhere already.
    const top = form.boxes.map(find).find((el) => el && shown(el));
    if (top && window.scrollY < 80 && top.getBoundingClientRect().top > window.innerHeight * 0.8) (top.closest("form") || top).scrollIntoView({ block: "start" });
    await say("said", { filled: form.boxes.length - open.size, missing: left.map((x) => x.label) });
  };

  const thanks = (company) => show({ tone: "done", title: "Sent", lines: [`${company || "The company"} has your application. You can close this tab.`] });

  // The app may be starting again at this moment, so an answer is worth waiting for.
  const ask = async (what, body) => {
    let got = await say(what, body);
    for (let i = 0; got.error && i < 20; i++) { await wait(3000); got = await say(what, body); }
    return got;
  };

  const first = await ask("form", { text: text() });
  if (first.arrived) return thanks(first.company);
  if (!first.form) return;
  const form = first.form;
  await fill(form, first.said);

  // After the user pressed Submit: a page that answers without loading anew is read for what it says.
  let pressed = 0;
  document.addEventListener("click", (e) => {
    const b = e.target.closest?.("button,input[type=submit],[role=button]");
    if (!e.isTrusted || !b || !/submit|apply|send/i.test(b.innerText || b.value || "")) return;
    pressed = Date.now();
    const changed = changes(form); // now, because the page may be gone in a moment
    if (changed.length) void say("said", { changed });
  }, true);
  document.addEventListener("submit", () => { pressed = Date.now(); }, true);
  for (let before = text(); ;) {
    await wait(1000);
    if (!pressed || Date.now() - pressed > 300000) continue;
    const now = text();
    if (now === before) continue;
    before = now;
    const got = await say("said", { pressed: true, text: now });
    if (got.arrived) return thanks(got.company);
  }
})();
