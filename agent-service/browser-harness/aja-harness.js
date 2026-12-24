// Auto Job Applier browser harness. Loaded with `--init-script` into the
// dedicated agent browser only. It never runs commands from the page and never
// sends data anywhere: it writes two kinds of console lines that the agent
// reads through Playwright MCP's browser_console_messages tool.
//
//   [AJA-FIELDS] {...}  form-control inventory (type, name, autocomplete, label, chosen file names)
//   [AJA-REC]    {...}  semantic user actions (role + label), for learning procedures
//   [AJA-BARRIER] {...} the send barrier was armed or released
//   [AJA-BLOCKED] {...} the barrier stopped the page from sending something
//   [AJA-FORM]   {...}  the finished form, once, when the agent presses F9 to hand it to the user's own Chrome
//
// What the user types is never recorded while they have control. Passwords, codes and card fields are redacted
// even for selects. Page scripts can print look-alike lines, so the agent
// treats everything here as untrusted evidence.
(() => {
  if (window.top !== window) return;
  // Click handlers, recorded as page scripts add them (this script runs first), so the
  // agent can tell a "Continue" that only shows the next step from one whose script
  // submits the form. The harness's own listeners use the original method and are
  // not recorded. Nothing here changes what a listener does.
  const addListener = EventTarget.prototype.addEventListener;
  const dropListener = EventTarget.prototype.removeEventListener;
  const handlers = new WeakMap(); // target -> [{type, fn}]
  // Events a pointer click on a button fires or can be hooked from: hover and focus
  // count, because a page can attach a submitting handler only when the pointer arrives.
  const CLICKISH = new Set(["click", "auxclick", "dblclick", "mousedown", "mouseup", "pointerdown", "pointerup",
    "touchstart", "touchend", "mouseover", "mouseenter", "pointerover", "pointerenter", "focus", "focusin"]);
  try {
    EventTarget.prototype.addEventListener = function (type, fn, opts) {
      try {
        if (fn && CLICKISH.has(String(type))) {
          const list = handlers.get(this) || [];
          list.push({ type: String(type), fn });
          handlers.set(this, list);
          later(); // a handler added after the last inventory must reach the agent too
        }
      } catch (_) { /* never break the page */ }
      return addListener.call(this, type, fn, opts);
    };
    EventTarget.prototype.removeEventListener = function (type, fn, opts) {
      try {
        const list = handlers.get(this);
        if (list) handlers.set(this, list.filter((h) => !(h.type === String(type) && h.fn === fn)));
      } catch (_) { /* never break the page */ }
      return dropListener.call(this, type, fn, opts);
    };
  } catch (_) { /* a frozen prototype: every handler then counts as unknown below */ }
  const wrapped = EventTarget.prototype.addEventListener !== addListener;

  // Send barrier. Before pressing a Next button the agent presses ScrollLock (a real key press,
  // which page scripts can't fake: their events are untrusted), and from then on this
  // document can't send anything: no form submission by any route, no fetch, XHR or beacon
  // that isn't a plain read. Pause releases it, just before an approved submit. The user is
  // told whenever it stops something. A page that sets out to defeat it can (it runs in
  // the same world); this is a second line behind asking the user, not a guarantee.
  // Keys Playwright can press (it knows F1 to F12 only) that type nothing and that pages
  // rarely use. They must match ARM_KEY and RELEASE_KEY in app/browser/gateway.py.
  const ARM = "ScrollLock", RELEASE = "Pause";
  let armed = false;
  const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);
  const block = (how, detail) => {
    try { console.info("[AJA-BLOCKED] " + JSON.stringify({ how, detail: String(detail || "").slice(0, 200), path: location.pathname, t: Date.now() })); }
    catch (_) { /* never break the page */ }
  };
  const announce = () => {
    try { console.info("[AJA-BARRIER] " + JSON.stringify({ armed, path: location.pathname, t: Date.now() })); } catch (_) { /* */ }
  };
  addListener.call(window, "keydown", (e) => {
    if (!e.isTrusted || (e.key !== ARM && e.key !== RELEASE)) return;
    armed = e.key === ARM;
    e.stopImmediatePropagation();
    e.preventDefault();
    announce();
  }, true);
  addListener.call(window, "submit", (e) => {
    if (!armed) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    block("submit", e.target && (e.target.action || e.target.id));
  }, true);
  try {
    const formSubmit = HTMLFormElement.prototype.submit;
    HTMLFormElement.prototype.submit = function () {
      if (armed) return block("form.submit()", this.action || this.id);
      return formSubmit.call(this);
    };
    const formRequest = HTMLFormElement.prototype.requestSubmit;
    if (formRequest) {
      HTMLFormElement.prototype.requestSubmit = function (...args) {
        if (armed) return block("form.requestSubmit()", this.action || this.id);
        return formRequest.apply(this, args);
      };
    }
    const pageFetch = window.fetch;
    if (pageFetch) {
      window.fetch = function (input, init) {
        const method = String((init && init.method) || (input && input.method) || "GET").toUpperCase();
        if (armed && !SAFE_METHODS.has(method)) {
          block("fetch " + method, typeof input === "string" ? input : input && input.url);
          return Promise.reject(new TypeError("blocked by the agent browser until you approve"));
        }
        return pageFetch.call(this, input, init);
      };
    }
    const xhrOpen = XMLHttpRequest.prototype.open;
    const xhrSend = XMLHttpRequest.prototype.send;
    const xhrMethod = new WeakMap();
    XMLHttpRequest.prototype.open = function (method, url, ...rest) {
      xhrMethod.set(this, [String(method || "GET").toUpperCase(), String(url || "")]);
      return xhrOpen.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function (...args) {
      const [method, url] = xhrMethod.get(this) || ["GET", ""];
      if (armed && !SAFE_METHODS.has(method)) return block("XMLHttpRequest " + method, url);
      return xhrSend.apply(this, args);
    };
    if (navigator.sendBeacon) {
      const beacon = navigator.sendBeacon.bind(navigator);
      navigator.sendBeacon = function (url, data) {
        if (armed) { block("sendBeacon", url); return false; }
        return beacon(url, data);
      };
    }
  } catch (_) { /* a locked-down page: the barrier is then partial, and the agent still asks first */ }
  const SENSITIVE = /pass(word|code)?|otp|one.?time|verif|captcha|\bpin\b|cvv|cvc|card|ssn|aadhaar|\bpan\b|secret|token|security answer/i;
  const text = (s, n = 200) => (s || "").replace(/\s+/g, " ").trim().slice(0, n);
  const visible = (node) => (node ? node.innerText || node.textContent || "" : "");

  const labelOf = (el) => {
    const aria = el.getAttribute("aria-label");
    if (aria) return text(aria);
    const by = el.getAttribute("aria-labelledby");
    if (by) {
      const t = by.split(/\s+/).map((id) => visible(document.getElementById(id))).join(" ");
      if (t.trim()) return text(t);
    }
    if (el.labels && el.labels.length) return text(visible(el.labels[0]));
    if (el.placeholder) return text(el.placeholder);
    if (el.tagName === "BUTTON" || el.tagName === "A") return text(visible(el), 120);
    return "";
  };
  // The name of the enclosing fieldset or named group: "Resume/CV" when the
  // file input itself is only labelled "Attach".
  const groupOf = (el) => {
    const box = el.closest("fieldset, [role=group], [role=region]");
    if (!box) return "";
    if (box.tagName === "FIELDSET") {
      const legend = box.querySelector(":scope > legend");
      if (legend) return text(visible(legend), 120);
    }
    return text(box.getAttribute("aria-label") || visible(document.getElementById(box.getAttribute("aria-labelledby") || "")), 120);
  };
  // Which form an element belongs to (index in document.forms, -1 for none), so the
  // agent picks the submit button of the form it filled, not a newsletter's.
  const formOf = (el) => {
    const f = el.form || el.closest("form");
    return f ? [...document.forms].indexOf(f) : -1;
  };
  const roleOf = (el) => {
    const r = el.getAttribute("role");
    if (r) return r;
    const t = (el.type || "").toLowerCase();
    if (el.tagName === "SELECT") return el.multiple ? "listbox" : "combobox";
    if (el.tagName === "TEXTAREA") return "textbox";
    if (el.tagName === "A") return "link";
    if (el.tagName === "BUTTON" || ["button", "submit", "reset", "file"].includes(t)) return "button";
    if (t === "checkbox" || t === "radio") return t;
    if (t === "number") return "spinbutton";
    return "textbox";
  };
  const sensitive = (el) =>
    (el.type || "").toLowerCase() === "password" ||
    /cc-|one-time-code|current-password|new-password/.test(el.autocomplete || "") ||
    SENSITIVE.test([el.name, el.id, el.autocomplete, labelOf(el)].join(" "));
  const emit = (kind, data) => {
    try { console.info("[AJA-" + kind + "] " + JSON.stringify(data)); } catch (_) { /* never break the page */ }
  };
  // The inventory is long and every opened list makes a new one, so it is written only when something in it
  // changed, and now and then again, because the browser keeps only a page's last 200 lines. Seven real forms in
  // a row failed when these lines alone passed a megabyte.
  const AGAIN_AFTER = 10000;
  let lastInventory = "", lastWritten = 0;
  const emitInventory = (data) => {
    let said;
    try { said = JSON.stringify(data, (k, v) => (v === "" || v === false || v === undefined ? undefined : v)); } catch (_) { return; }
    if (said === lastInventory && Date.now() - lastWritten < AGAIN_AFTER) return;
    lastInventory = said; lastWritten = Date.now();
    try { console.info("[AJA-FIELDS] " + said); } catch (_) { /* never break the page */ }
  };


  // What a click on `el` can run. Any one handler that may send data makes the
  // whole control "submits" or "unknown"; the agent then asks before pressing it.
  const SENDS = /[Ss]ubmit|fetch|XMLHttpRequest|sendBeacon|ajax|\b(post|POST|Post)\b|dispatchEvent|\bclick\b|\.action\b|formAction|\beval\b|\bFunction\b|import\s*\(|WebSocket|postMessage|\bopen\s*\(|navigator|\bforms?\b|FormData|\bsrc\b/;
  const READS = new Set(["preventDefault", "stopPropagation", "stopImmediatePropagation", "getElementById",
    "querySelector", "querySelectorAll", "closest", "contains", "add", "remove", "toggle", "setAttribute",
    "removeAttribute", "getAttribute", "hasAttribute", "toggleAttribute", "scrollIntoView", "scrollTo", "focus", "blur"]);
  const SHOWS = /(^|\.)(hidden|className|textContent|innerText|disabled|checked|open|ariaExpanded|ariaHidden)$|\.style\.[\w$]+$/;
  const KEYWORDS = new Set(["if", "for", "while", "switch", "catch", "function", "return", "typeof", "with"]);
  const PAGE = /\b(?:window\.|document\.)?location(?:\.href)?\s*=\s*(["'])[^"'`$\\+]*\1(?=\s*(?:[;}\n]|$))/g;
  const judge = (fn) => {
    if (typeof fn !== "function") return "unknown"; // a {handleEvent} object: its method can't be read here
    let src;
    try { src = Function.prototype.toString.call(fn); } catch (_) { return "unknown"; }
    if (src.length > 4000 || /\[native code\]/.test(src)) return "unknown"; // a bundle, or submit.bind(form)
    if (SENDS.test(src)) return "submits";
    // Drop the function's own header, then any jump to a fixed page ("location='/step2'").
    const body = src.replace(/^\s*(async\s+)?function\s*[\w$]*\s*\([^)]*\)/, "").replace(PAGE, "");
    if (/\blocation\b|\bhref\b|\bhistory\b|`|\$\{/.test(body)) return "unknown"; // a page built from typed values
    const code = body.replace(/(["'])(?:\\.|(?!\1).)*\1/g, "''");
    const calls = [...code.matchAll(/([A-Za-z_$][\w$]*)\s*\(/g)].map((m) => m[1]);
    if (!calls.every((c) => KEYWORDS.has(c) || READS.has(c))) return "unknown";
    // Only show or hide things. Setting a handler, a button's type or anything else
    // could turn the next click into a submit, so it can't be called safe.
    const targets = [...code.matchAll(/([\w$.\]\[']+)\s*(?:[-+*\/]?=(?!=)|\+\+|--)/g)].map((m) => m[1]);
    return targets.every((t) => SHOWS.test(t)) ? "safe" : "unknown";
  };
  const RANK = { none: 0, safe: 1, unknown: 2, submits: 3 };
  const worst = (a, b) => (RANK[b] > RANK[a] ? b : a);
  const clickScripts = (el) => {
    let verdict = wrapped ? "none" : "unknown";
    for (let node = el; node; node = node === document ? window : node === window ? null : (node.parentNode || node.host || document)) {
      for (const prop of ["onclick", "onmousedown", "onmouseup", "onpointerdown", "onpointerup", "onmouseover", "onfocus"]) {
        let fn = null;
        try { fn = node[prop]; } catch (_) { fn = null; }
        if (fn) verdict = worst(verdict, judge(fn));
      }
      for (const h of handlers.get(node) || []) verdict = worst(verdict, judge(h.fn));
      if (verdict === "submits") break;
    }
    return verdict;
  };

  // The nearest heading or bold line above each field, in document order: "Emergency
  // contact" in bold, with no heading or fieldset, still says whose details follow.
  // Field labels are not markers, and neither is a line that ends like a question.
  const CONTROL = "input, select, textarea, button";
  const isMarker = (el) => {
    if (el.closest("label") || el.querySelector(CONTROL)) return false;
    const t = text(visible(el), 120);
    if (!t || t.length > 60 || t.split(" ").length > 8 || /[*?]\s*$/.test(t)) return false;
    if (/^H[1-6]$/.test(el.tagName) || el.getAttribute("role") === "heading" || el.tagName === "LEGEND") return true;
    if (el.tagName === "B" || el.tagName === "STRONG") return true;
    let weight = 400;
    try { weight = parseInt(getComputedStyle(el).fontWeight, 10) || 400; } catch (_) { /* detached */ }
    // Only an element that holds the text itself, so a bold wrapper doesn't count twice.
    return weight >= 600 && [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
  };
  const markersFor = (fields) => {
    const out = new Map();
    let current = "";
    const walker = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_ELEMENT);
    const wanted = new Set(fields);
    for (let el = walker.currentNode; el; el = walker.nextNode()) {
      if (wanted.has(el)) out.set(el, current);
      else if (el instanceof HTMLElement && !el.closest(CONTROL) && isMarker(el)) current = text(visible(el), 120);
    }
    return out;
  };

  // A file box behind a styled button: one pixel large, see-through, cut off or not drawn at all.
  const outOfSight = (el) => {
    const r = el.getBoundingClientRect(), css = getComputedStyle(el);
    return r.width < 20 || r.height < 8 || Number(css.opacity) < 0.1 || css.visibility === "hidden" || css.display === "none" || /rect\(0/.test(css.clip);
  };

  const inventory = () => {
    const elements = [...document.querySelectorAll("input, select, textarea")]
      .filter((el) => (el.type || "").toLowerCase() !== "hidden")
      .slice(0, 200);
    const markers = markersFor(elements);
    const fields = elements
      .map((el) => ({
        tag: el.tagName.toLowerCase(), type: (el.type || "").toLowerCase(), id: text(el.id, 80),
        name: text(el.name, 80), autocomplete: text(el.autocomplete, 40), label: labelOf(el),
        role: roleOf(el), required: !!el.required, disabled: !!el.disabled, accept: text(el.accept, 80),
        group: groupOf(el), form: formOf(el), marker: markers.get(el) || "",
        multiple: !!el.multiple,
        files: el.type === "file" && el.files ? [...el.files].map((f) => text(f.name, 120)) : undefined,
        hidden: el.type === "file" && outOfSight(el) && !(el.name && el.form?.method === "post") ? 1 : undefined, // the form itself doesn't send it: only the page can say that it has the file
      }));
    // Buttons, so the agent can tell a control that only moves to the next
    // step (type=button) from one that submits the form (the default type of
    // a <button> inside a form). `handlers` judges every script that a click on
    // it can run, its own and its ancestors' up to the window: "none", "safe"
    // (only shows, hides or opens a fixed page), "submits" or "unknown".
    const controls = [...document.querySelectorAll("button, input[type=submit], input[type=button], input[type=image], [role=button]")]
      .slice(0, 100)
      .map((el) => {
        const tag = el.tagName.toLowerCase();
        const type = tag === "button" || tag === "input" ? (el.type || "").toLowerCase() : "";
        const label = tag === "input" ? text(el.value || el.getAttribute("aria-label") || "", 120) : labelOf(el);
        const inline = [el.getAttribute("onclick"), el.getAttribute("formaction")].join(" ");
        // "no" and not false: a value left out reads as the careful answer (app/browser/observer.py).
        return { tag, type, label, in_form: el.form || el.closest("form") ? true : 0, form: formOf(el),
                 inline_submit: /submit\s*\(|requestSubmit|formaction|\.action\s*=/.test(inline) ? true : 0,
                 handlers: clickScripts(el) };
      });
    emitInventory({ path: location.pathname, fields, controls });
  };
  // Some sites take no application from this browser (Lever), so the user finishes the form in their own Chrome, with
  // the answers that stand here. The agent asks for them with a real press of F9 (COPY_KEY in app/browser/policy.py).
  // Left out: files, passwords, codes, and whatever the site keeps in hidden boxes, but for the place that goes with a typed city.
  const COPY = "F9";
  const questionOf = (el) => {
    const own = labelOf(el);
    const block = el.closest("li, fieldset, [role=group], [role=radiogroup]");
    if (own && own !== el.placeholder && !["checkbox", "radio"].includes(el.type)) return own;
    const said = block && block.querySelector("legend, [class*=label], label");
    return (said && !said.contains(el) && text(visible(said))) || own;
  };
  const copyForm = () => {
    const about = (el) => [el.name, el.id, labelOf(el), groupOf(el)].join(" ").replace(/[_-]/g, " ");
    const resume = [...document.querySelectorAll("input[type=file]")].find((el) => /\b(resume|cv)\b/i.test(about(el)));
    const root = (resume && resume.form) || [...document.forms].sort((a, b) => b.elements.length - a.elements.length)[0] || document;
    const count = new Map(), boxes = [];
    for (const el of root.querySelectorAll("input, select, textarea")) {
      const t = (el.type || "").toLowerCase();
      if (["file", "hidden", "submit", "button", "reset", "image", "password"].includes(t) || el.disabled) continue;
      const nth = count.get(el.tagName + el.name) || 0; count.set(el.tagName + el.name, nth + 1);
      if (/captcha/i.test(el.name + el.id) || /cc-|one-time-code/.test(el.autocomplete || "")) continue;
      const box = { n: el.name, i: el.id, k: nth || undefined, l: questionOf(el), v: el.value };
      const frame = el.getAttribute("role") === "combobox" && el.closest('[class*="__control"], [class*="-control"]'); // react-select shows its choice beside the box
      if (frame) {
        const said = [...frame.querySelectorAll('[class*="single-value"], [class*="singleValue"], [class*="multi-value__label"]')].map((x) => text(x.innerText, 200)).filter(Boolean);
        const flag = [...(frame.querySelector('[class*="iti__flag"]')?.classList || [])].map((c) => /^iti__([a-z]{2})$/.exec(c)?.[1]).find(Boolean); // "+91" alone could be several countries
        if (said.length) boxes.push({ ...box, t: "pick", v: said, f: flag });
      }
      else if (t === "checkbox" || t === "radio") { if (el.checked) boxes.push({ ...box, t: t === "radio" ? "radio" : "check", x: labelOf(el) }); }
      else if (!el.value) continue;
      else if (el.tagName === "SELECT") boxes.push({ ...box, t: "select", x: text(el.selectedOptions[0]?.text) });
      else boxes.push({ ...box, t: el.tagName === "TEXTAREA" ? "area" : el.id === "location-input" && root.querySelector("#selected-location") ? "city" : "text" });
    }
    try { console.info("[AJA-FORM] " + JSON.stringify({ path: location.pathname, boxes: boxes.slice(0, 200), t: Date.now() })); } catch (_) { /* never break the page */ }
  };
  addListener.call(window, "keydown", (e) => {
    if (!e.isTrusted || e.key !== COPY) return;
    e.stopImmediatePropagation(); e.preventDefault();
    copyForm();
  }, true);

  let timer = null;
  const later = () => { clearTimeout(timer); timer = setTimeout(inventory, 400); };

  const record = (type, el, extra = {}) =>
    emit("REC", { type, role: roleOf(el), label: labelOf(el), path: location.pathname, t: Date.now(), ...extra });

  addListener.call(document, "change", (e) => {
    const el = e.target;
    if (!(el instanceof Element)) return;
    const t = (el.type || "").toLowerCase();
    if (t === "checkbox") record(el.checked ? "check" : "uncheck", el, { redacted: sensitive(el) });
    else if (t === "radio") record("check", el, { redacted: sensitive(el) });
    else if (el.tagName === "SELECT") {
      const red = sensitive(el);
      record("select", el, { redacted: red, value: red ? "" : text(el.selectedOptions[0]?.text, 120) });
    } else if (t === "file") record("upload", el, { redacted: true });
    else record("fill", el, { redacted: true }); // typed text is never recorded
    later();
  }, true);

  addListener.call(document, "click", (e) => {
    const el = e.target instanceof Element
      ? e.target.closest("button, a, [role=button], [role=tab], [role=option], [role=menuitem], [role=link], summary")
      : null;
    if (el) record("click", el, { redacted: false });
  }, true);

  addListener.call(document, "submit", (e) => {
    if (e.target instanceof HTMLFormElement) record("submit", e.target, { redacted: false });
  }, true);

  // A Yes/No question made of two buttons (Ashby) shows the answer only in its looks. Say it in the
  // page's accessible names too (aria-pressed), so the agent can read back what is chosen.
  const TURNED_ON = /(^|[-_])(active|selected|checked|pressed|on)($|[-_\d])/i;
  const firstLook = new WeakMap();
  const markPressed = () => {
    for (const yes of document.querySelectorAll("button")) {
      if (!/^\s*yes\s*$/i.test(yes.textContent)) continue;
      const pair = [...yes.parentElement.children].filter((x) => x.tagName === "BUTTON");
      if (pair.length !== 2 || !pair.some((x) => /^\s*no\s*$/i.test(x.textContent))) continue;
      const own = pair.some((x) => ["aria-pressed", "aria-checked"].some((a) => x.hasAttribute(a)) && !firstLook.has(x));
      if (own) continue; // the page says it itself
      const names = pair.map((x) => new Set(x.classList));
      pair.forEach((x, i) => { if (!firstLook.has(x)) firstLook.set(x, new Set([...names[i]].filter((c) => !TURNED_ON.test(c)))); });
      const down = pair.map((x, i) => [...names[i]].some((c) => !names[1 - i].has(c) && !firstLook.get(x).has(c)));
      pair.forEach((x, i) => {
        const now = String(down[i] && !down[1 - i]);
        if (x.getAttribute("aria-pressed") !== now) x.setAttribute("aria-pressed", now);
      });
    }
  };

  const badge = () => {
    if (document.getElementById("__aja_badge") || !document.body) return;
    const host = document.createElement("div");
    host.id = "__aja_badge";
    host.style.cssText = "position:fixed;left:8px;bottom:8px;z-index:2147483647;pointer-events:none";
    host.attachShadow({ mode: "closed" }).innerHTML =
      '<span style="font:12px system-ui;background:#1f2937;color:#fff;padding:3px 8px;border-radius:6px;opacity:.85">' +
      "Agent browser · actions can be observed during handoff</span>";
    document.body.appendChild(host);
  };

  const start = () => {
    badge();
    inventory();
    markPressed();
    let marking = false;
    new MutationObserver(() => {
      if (marking) return;
      marking = true;
      requestAnimationFrame(() => { marking = false; markPressed(); });
    }).observe(document.documentElement, { childList: true, subtree: true, attributes: true, attributeFilter: ["class"] });
    new MutationObserver(later).observe(document.documentElement, { childList: true, subtree: true });
  };
  if (document.readyState === "loading") addListener.call(document, "DOMContentLoaded", start, { once: true });
  else start();
})();
