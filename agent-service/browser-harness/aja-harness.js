// Auto Job Applier browser harness. Loaded with `--init-script` into the
// dedicated agent browser only. It never runs commands from the page and never
// sends data anywhere: it writes two kinds of console lines that the agent
// reads through Playwright MCP's browser_console_messages tool.
//
//   [AJA-FIELDS] {...}  form-control inventory (type, name, autocomplete, label, chosen file names)
//   [AJA-REC]    {...}  semantic user actions (role + label), for learning procedures
//
// Typed text is never recorded. Passwords, codes and card fields are redacted
// even for selects. Page scripts can print look-alike lines, so the agent
// treats everything here as untrusted evidence.
(() => {
  if (window.top !== window) return;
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

  const inventory = () => {
    const fields = [...document.querySelectorAll("input, select, textarea")]
      .filter((el) => (el.type || "").toLowerCase() !== "hidden")
      .slice(0, 200)
      .map((el) => ({
        tag: el.tagName.toLowerCase(), type: (el.type || "").toLowerCase(), id: text(el.id, 80),
        name: text(el.name, 80), autocomplete: text(el.autocomplete, 40), label: labelOf(el),
        role: roleOf(el), required: !!el.required, disabled: !!el.disabled, accept: text(el.accept, 80),
        group: groupOf(el), form: formOf(el),
        multiple: !!el.multiple,
        files: el.type === "file" && el.files ? [...el.files].map((f) => text(f.name, 120)) : undefined,
      }));
    // Buttons, so the agent can tell a control that only moves to the next
    // step (type=button) from one that submits the form (the default type of
    // a <button> inside a form). Inline handlers that call submit() count as
    // submitting; handlers added with addEventListener can't be seen.
    const controls = [...document.querySelectorAll("button, input[type=submit], input[type=button], input[type=image], [role=button]")]
      .slice(0, 100)
      .map((el) => {
        const tag = el.tagName.toLowerCase();
        const type = tag === "button" || tag === "input" ? (el.type || "").toLowerCase() : "";
        const label = tag === "input" ? text(el.value || el.getAttribute("aria-label") || "", 120) : labelOf(el);
        const inline = [el.getAttribute("onclick"), el.getAttribute("formaction")].join(" ");
        return { tag, type, label, in_form: !!(el.form || el.closest("form")), form: formOf(el),
                 inline_submit: /submit\s*\(|requestSubmit|formaction|\.action\s*=/.test(inline) };
      });
    emit("FIELDS", { path: location.pathname, fields, controls });
  };
  let timer = null;
  const later = () => { clearTimeout(timer); timer = setTimeout(inventory, 400); };

  const record = (type, el, extra = {}) =>
    emit("REC", { type, role: roleOf(el), label: labelOf(el), path: location.pathname, t: Date.now(), ...extra });

  document.addEventListener("change", (e) => {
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

  document.addEventListener("click", (e) => {
    const el = e.target instanceof Element
      ? e.target.closest("button, a, [role=button], [role=tab], [role=option], [role=menuitem], [role=link], summary")
      : null;
    if (el) record("click", el, { redacted: false });
  }, true);

  document.addEventListener("submit", (e) => {
    if (e.target instanceof HTMLFormElement) record("submit", e.target, { redacted: false });
  }, true);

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
    new MutationObserver(later).observe(document.documentElement, { childList: true, subtree: true });
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true });
  else start();
})();
