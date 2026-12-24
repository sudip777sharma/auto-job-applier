"""An in-memory stand-in for Playwright MCP.

It renders snapshots in the same text format as Playwright MCP 0.0.88
(``### Page`` / ``### Snapshot`` sections, ARIA YAML lines with ``[ref=eN]``)
and applies browser_fill_form the way the real tool does: field by field,
stopping at the first failure. It is a test double, not a browser: layout,
events and JavaScript validation are not modelled.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from app.browser.gateway import ToolSpec
from app.browser.policy import ARM_KEY, COPY_KEY, RELEASE_KEY


@dataclass
class El:
    role: str
    name: str
    ref: str | None = None
    value: str | None = None
    checked: bool = False
    required: bool = False
    disabled: bool = False
    invalid: bool = False
    options: list[str] = field(default_factory=list)
    selected: str | None = None
    placeholder: str | None = None
    children: list["El"] = field(default_factory=list)
    on_fill: Callable[[str], str] | None = None  # e.g. a phone mask
    on_click: Callable[["FakePage"], None] | None = None
    url: str | None = None
    level: int | None = None
    pointer: bool = False  # rendered as [cursor=pointer] after the ref, like Playwright
    base_uri: str | None = None  # iframes: rendered as a /baseURI property


def _attrs(el: El) -> str:
    out = ""
    if el.checked:
        out += " [checked]"
    if el.disabled:
        out += " [disabled]"
    if el.invalid:
        out += " [invalid]"
    if el.required:
        out += " [required]"
    if el.level:
        out += f" [level={el.level}]"
    if el.ref:
        out += f" [ref={el.ref}]"
        if el.pointer:
            out += " [cursor=pointer]"
    return out


@dataclass
class FakePage:
    url: str
    title: str
    elements: list[El]
    texts: list[str] = field(default_factory=list)
    heading: str | None = "Job Application Form"
    inventory: list[dict] | None = None  # what the harness init script would report
    controls: list[dict] | None = None  # buttons as the harness reports them (tag, type, label, in_form, inline_submit)
    recorded: list[dict] = field(default_factory=list)  # harness [AJA-REC] events
    armed: bool = False  # the harness's send barrier (ScrollLock arms, Pause releases)
    barrier_log: list[str] = field(default_factory=list)  # [AJA-BARRIER] / [AJA-BLOCKED] console lines

    def send(self, how: str = "form.submit()") -> bool:
        """What a page script does to send the form: stopped while the barrier is armed."""
        if self.armed:
            self.barrier_log.append("[AJA-BLOCKED] " + json.dumps({"how": how, "detail": "", "path": "/", "t": 0}))
            return False
        return True

    def all(self) -> list[El]:
        out: list[El] = []

        def walk(e: El) -> None:
            out.append(e)
            for c in e.children:
                walk(c)

        for e in self.elements:
            walk(e)
        return out

    def find(self, ref: str) -> El | None:
        return next((e for e in self.all() if e.ref == ref), None)

    def render(self) -> str:
        lines: list[str] = []

        def visit(e: El, depth: int) -> None:
            pad = "  " * depth
            key = f'{e.role} {json.dumps(e.name)}' if e.name else e.role
            key += _attrs(e)
            if e.role == "combobox" and e.options:
                lines.append(f"{pad}- {key}:")
                for opt in e.options:
                    sel = " [selected]" if opt == (e.selected or e.options[0]) else ""
                    lines.append(f'{pad}  - option {json.dumps(opt)}{sel}')
            elif e.url is not None:
                lines.append(f"{pad}- {key}:")
                lines.append(f"{pad}  - /url: {e.url}")
            elif e.placeholder is not None:
                lines.append(f"{pad}- {key}:")
                lines.append(f"{pad}  - /placeholder: {e.placeholder}")
                if e.value:
                    lines.append(f"{pad}  - text: {e.value}")
            elif e.children or e.base_uri is not None:
                lines.append(f"{pad}- {key}:")
                if e.base_uri is not None:
                    lines.append(f"{pad}  - /baseURI: {e.base_uri}")
                for c in e.children:
                    visit(c, depth + 1)
            elif e.value:
                lines.append(f"{pad}- {key}: {e.value}")
            else:
                lines.append(f"{pad}- {key}")

        if self.heading:
            lines.append(f'- heading {json.dumps(self.heading)} [level=1] [ref=e1]')
        for t in self.texts:
            lines.append(f"- paragraph: {json.dumps(t)}")
        for e in self.elements:
            visit(e, 0)
        body = "\n".join(lines)
        return (
            "### Page\n"
            f"- Page URL: {self.url}\n- Page Title: {self.title}\n"
            "### Snapshot r1\n```yaml\n" + body + "\n```\n"
        )


class FakeMcp:
    def __init__(self, page: FakePage, *, target_key: str = "target", pages: dict[str, FakePage] | None = None,
                 harness: bool = False) -> None:
        self.page = page
        self.pages = pages or {}
        self.harness = harness
        self.last_upload: list[str] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.target_key = target_key
        self.fronted = 0  # times a tab was brought to the front

    async def list_tools(self) -> list[ToolSpec]:
        el = {"type": "object", "properties": {self.target_key: {"type": "string"}, "element": {"type": "string"}}}
        fill_item = {"type": "object", "properties": {self.target_key: {}, "name": {}, "type": {}, "value": {}}}
        return [
            ToolSpec("browser_navigate", {"type": "object", "properties": {"url": {"type": "string"}}}),
            ToolSpec("browser_snapshot", {"type": "object", "properties": {}}),
            ToolSpec("browser_fill_form", {"type": "object", "properties": {"fields": {"type": "array", "items": fill_item}}}),
            ToolSpec("browser_click", el),
            ToolSpec("browser_file_upload", {"type": "object", "properties": {"paths": {"type": "array"}}}),
            ToolSpec("browser_evaluate", {"type": "object", "properties": {}}),
        ] + ([ToolSpec("browser_console_messages", {"type": "object", "properties": {}}),
              ToolSpec("browser_take_screenshot", {"type": "object", "properties": {}}),
              ToolSpec("browser_press_key", {"type": "object", "properties": {"key": {"type": "string"}}}),
              ToolSpec("browser_tabs", {"type": "object", "properties": {"action": {"type": "string"},
                                                                         "index": {"type": "number"}}}),
              ToolSpec("browser_wait_for", {"type": "object", "properties": {"time": {"type": "number"}}})]
             if self.harness else [])

    async def call(self, name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((name, arguments))
        if name == "browser_navigate":
            if arguments["url"] in self.pages:
                self.page = self.pages[arguments["url"]]
            return "### Ran Playwright code\n```js\nawait page.goto()\n```\n" + self.page.render()
        if name == "browser_snapshot":
            return self.page.render()
        if name == "browser_fill_form":
            for f in arguments["fields"]:
                el = self.page.find(f[self.target_key])
                if el is None:
                    return f"### Error\nError: Ref {f[self.target_key]} not found in the current page snapshot."
                if f["type"] in {"checkbox", "radio"}:
                    if f["type"] == "radio":
                        for other in self.page.all():
                            if other.role == "radio" and other is not el and _same_group(self.page, other, el):
                                other.checked = False
                    el.checked = f["value"] == "true"
                elif f["type"] == "combobox":
                    if f["value"] not in el.options:
                        return f"### Error\nError: option {f['value']!r} not found"
                    el.selected = f["value"]
                else:
                    el.value = el.on_fill(f["value"]) if el.on_fill else f["value"]
            return "### Ran Playwright code\n```js\n// filled\n```"
        if name == "browser_click":
            el = self.page.find(arguments[self.target_key])
            if el is None:
                return "### Error\nError: ref not found"
            if el.on_click:
                el.on_click(self.page)
            return self.page.render()
        if name == "browser_file_upload":
            self.last_upload = list(arguments.get("paths") or [])
            for f in self.page.inventory or []:
                if f.get("type") == "file":
                    f["files"] = [p.replace("\\", "/").rsplit("/", 1)[-1] for p in self.last_upload]
            return "### Result\nFiles uploaded"
        if name == "browser_console_messages":
            lines = []
            if self.page.inventory is not None or self.page.controls is not None:
                from urllib.parse import urlsplit

                payload = {"path": urlsplit(self.page.url).path or "/", "fields": self.page.inventory or [],
                           "controls": self.page.controls or []}
                lines.append("[INFO] [AJA-FIELDS] " + json.dumps(payload) + " @ :1")
            lines += ["[INFO] [AJA-REC] " + json.dumps(r) + " @ :1" for r in self.page.recorded]
            lines += [f"[INFO] {line} @ :1" for line in self.page.barrier_log]
            return "### Result\nTotal messages: %d\n\n" % len(lines) + "\n".join(lines)
        if name == "browser_press_key":
            key = arguments.get("key", "")
            if not playwright_knows(key):  # as strict as the real browser: F23 is "Unknown key"
                return f'### Error\nError: keyboard.press: Unknown key: "{key}"'
            if key in {ARM_KEY, RELEASE_KEY}:
                self.page.armed = key == ARM_KEY
                self.page.barrier_log.append("[AJA-BARRIER] " + json.dumps({"armed": self.page.armed, "path": "/", "t": 0}))
            if key == COPY_KEY:  # the harness writes the finished form to the console
                boxes = [{"n": el.ref, "i": "", "t": {"checkbox": "check", "radio": "radio"}.get(el.role, "text"), "l": el.name, "v": el.value or "on"}
                         for el in self.page.all() if el.ref and (el.value or el.checked) and el.role in {"textbox", "checkbox", "radio"}]
                self.page.barrier_log.append("[AJA-FORM] " + json.dumps({"path": "/", "boxes": boxes, "t": len(self.page.barrier_log)}))
            return "### Result\nPressed"
        if name == "browser_tabs":
            if arguments.get("action") == "select":
                if arguments.get("index") != 0:
                    return f"### Error\nError: Tab {arguments.get('index')} not found"
                self.fronted += 1
            return f"### Result\n- 0: (current) [{self.page.title}]({self.page.url})"
        if name == "browser_wait_for":
            return "### Result\nWaited"
        if name == "browser_take_screenshot":
            return "### Result\nScreenshot saved"
        raise AssertionError(f"unexpected tool {name}")


# Every key name Playwright 1.57's US keyboard accepts (playwright-core lib/server/input.js,
# buildLayoutClosure over usKeyboardLayout.js): codes, the four modifier aliases and Enter's,
# and the character each key types with and without Shift. Anything else is "Unknown key".
_NAMED_KEYS = frozenset("""
Alt AltGraph AltLeft AltRight ArrowDown ArrowLeft ArrowRight ArrowUp Backquote Backslash Backspace BracketLeft
BracketRight CapsLock Comma ContextMenu Control ControlLeft ControlRight Delete Digit0 Digit1 Digit2 Digit3 Digit4
Digit5 Digit6 Digit7 Digit8 Digit9 End Enter Equal Escape F1 F2 F3 F4 F5 F6 F7 F8 F9 F10 F11 F12 Home Insert KeyA
KeyB KeyC KeyD KeyE KeyF KeyG KeyH KeyI KeyJ KeyK KeyL KeyM KeyN KeyO KeyP KeyQ KeyR KeyS KeyT KeyU KeyV KeyW KeyX
KeyY KeyZ Meta MetaLeft MetaRight Minus NumLock Numpad0 Numpad1 Numpad2 Numpad3 Numpad4 Numpad5 Numpad6 Numpad7
Numpad8 Numpad9 NumpadAdd NumpadDecimal NumpadDivide NumpadEnter NumpadMultiply NumpadSubtract PageDown PageUp
Pause Period PrintScreen Quote ScrollLock Semicolon Shift ShiftLeft ShiftRight Slash Space Tab ControlOrMeta
""".split())
_TYPED = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789`~!@#$%^&*()-_=+[]{}\\|;:'\",.<>/? \n\r")


def playwright_knows(key: str) -> bool:
    """Whether Playwright's keyboard.press accepts ``key``, including combinations like Shift+A."""
    if not key:
        return False
    parts = [key] if key == "+" else key.split("+")
    return all(p in _NAMED_KEYS or (len(p) == 1 and p in _TYPED) for p in parts)


def _same_group(page: FakePage, a: El, b: El) -> bool:
    for e in page.all():
        if a in e.children and b in e.children:
            return True
    return False


def application_page(url: str = "http://127.0.0.1:8765/job-application.html") -> FakePage:
    """Mirrors test-pages/job-application.html, plus the hard cases."""

    def on_submit(page: FakePage) -> None:
        page.texts.append("Test submission successful")

    return FakePage(
        url=url,
        title="Auto Job Applier Test Form",
        elements=[
            El("textbox", "Full Name", "e5", required=True),
            El("textbox", "Email", "e7", required=True),
            El("textbox", "Phone", "e8", on_fill=lambda v: "".join(ch for ch in v if ch.isdigit())[-10:]),
            El("spinbutton", "Years of Experience", "e9"),
            El("combobox", "Preferred Location", "e11", options=["Select", "Pune", "Bengaluru"]),
            El("checkbox", "Java", "e13"),
            El("checkbox", "Spring Boot", "e15"),
            El("checkbox", "Python", "e16"),
            El("textbox", "Notice Period", "e17", placeholder="e.g. 30 days"),
            El("textbox", "Expected CTC (LPA)", "e18", required=True),
            El("radiogroup", "Willing to relocate?", None, children=[
                El("radio", "Yes", "e20"), El("radio", "No", "e21"),
            ]),
            El("textbox", "Why are you interested?", "e23"),
            El("checkbox", "I declare that the information provided is true and correct", "e25", required=True),
            El("button", "Submit Application", "e27", on_click=on_submit),
        ],
    )
