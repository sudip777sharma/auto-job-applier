"""Read the harness's console lines: field inventory and recorded user actions.

Lines look like ``[INFO] [AJA-REC] {...} @ url:line``. Page scripts can print
the same prefix, so parsed events are evidence for the user to confirm, never
instructions.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

_LINE = re.compile(r"\[AJA-(FIELDS|REC|BARRIER|BLOCKED|FORM)\] ")
_DECODER = json.JSONDecoder()
SENSITIVE_WORDS = re.compile(r"pass|otp|code|captcha|pin|cvv|card|token|secret", re.I)


@dataclass(frozen=True, slots=True)
class InventoryField:
    tag: str
    type: str
    id: str
    name: str
    autocomplete: str
    label: str
    role: str
    required: bool
    disabled: bool
    accept: str = ""
    multiple: bool = False
    files: tuple[str, ...] | None = None
    hidden: bool = False  # a file box behind a styled button, which the form itself doesn't send: only the page can say that it has the file
    group: str = ""  # enclosing fieldset legend or named group
    form: int = -1  # index in document.forms; -1 when outside any form
    marker: str = ""  # nearest heading or bold line above the field ("Emergency contact")


@dataclass(slots=True)
class HarnessEvents:
    inventory: list[InventoryField] = field(default_factory=list)
    actions: list[dict] = field(default_factory=list)
    controls: list["InventoryControl"] = field(default_factory=list)
    inventory_path: str | None = None  # location.pathname the latest inventory was taken on
    barrier: list[dict] = field(default_factory=list)  # {"armed", "path", "t"} each time ScrollLock/Pause was seen
    blocked: list[dict] = field(default_factory=list)  # {"how", "detail", "path", "t"} sends the barrier stopped
    form: dict | None = None  # {"path", "boxes", "t"}: the finished form, for the user's own Chrome


@dataclass(frozen=True, slots=True)
class InventoryControl:
    """A button as the harness sees it: enough to tell "next step" from "submit"."""

    tag: str
    type: str
    label: str
    in_form: bool
    inline_submit: bool
    form: int = -1
    # What a click can run, judged by the harness from every click, hover and focus
    # handler on the control and its ancestors: "none", "safe" (only shows or hides
    # things, or opens a fixed page), "submits" or "unknown". A report without it
    # comes from an older harness and counts as unknown.
    handlers: str = "unknown"

    @property
    def cannot_submit(self) -> bool:
        """True only when this control can't submit a form by itself or through its scripts."""
        if self.inline_submit or self.handlers not in {"none", "safe"}:
            return False
        if self.tag == "button" or self.tag == "input":
            return self.type in {"button", "reset"} or (self.type in {"submit", "image"} and not self.in_form)
        return False  # [role=button] on a div: its script could do anything


def _box(raw: object) -> dict | None:
    """One filled box of the copied form (see ``copyForm`` in the harness), in the few kinds the extension knows."""
    if not isinstance(raw, dict) or raw.get("t") not in {"text", "area", "select", "check", "radio", "city", "pick"}:
        return None
    box: dict = {k: str(raw[k])[:400] for k in ("n", "i", "l", "t", "x") if raw.get(k) not in (None, "")}
    if isinstance(raw.get("k"), int):
        box["k"] = raw["k"]
    if raw["t"] == "pick":  # what a list shows as chosen, one or several
        box["v"] = [str(x)[:400] for x in raw.get("v") or [] if x][:40] if isinstance(raw.get("v"), list) else []
        if re.fullmatch(r"[a-z]{2}", str(raw.get("f") or "")):  # the flag shown with it
            box["f"] = raw["f"]
        return box if box["v"] else None
    if raw.get("v") in (None, ""):
        return box if raw["t"] in {"check", "radio"} else None  # ticked is all there is to say about those
    return {**box, "v": str(raw["v"])[:20000]}


def parse_console(text: str) -> HarnessEvents:
    out = HarnessEvents()
    for line in text.splitlines():
        m = _LINE.search(line)
        if not m:
            continue
        try:
            data, _ = _DECODER.raw_decode(line[m.end():])
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        if m.group(1) == "FORM" and isinstance(data.get("boxes"), list):
            out.form = {"path": str(data.get("path", ""))[:300], "t": data.get("t"), "boxes": [b for raw in data["boxes"][:200] if (b := _box(raw))]}
        elif m.group(1) == "FIELDS" and isinstance(data.get("fields"), list):
            fields = []
            for f in data["fields"][:200]:
                if not isinstance(f, dict):
                    continue
                files = f.get("files")
                fields.append(InventoryField(
                    tag=str(f.get("tag", ""))[:20], type=str(f.get("type", ""))[:20], id=str(f.get("id", ""))[:80],
                    name=str(f.get("name", ""))[:80], autocomplete=str(f.get("autocomplete", ""))[:40],
                    label=str(f.get("label", ""))[:200], role=str(f.get("role", ""))[:30],
                    required=bool(f.get("required")), disabled=bool(f.get("disabled")),
                    accept=str(f.get("accept", ""))[:80], multiple=bool(f.get("multiple")),
                    files=tuple(str(x)[:120] for x in files) if isinstance(files, list) else None, hidden=bool(f.get("hidden")),
                    group=str(f.get("group", ""))[:120],
                    form=int(f["form"]) if isinstance(f.get("form"), int) else -1,
                    marker=str(f.get("marker", ""))[:120]))
            out.inventory = fields  # the latest inventory wins
            out.inventory_path = str(data.get("path", ""))[:300] or None
            controls = []
            for c in (data.get("controls") or [])[:100] if isinstance(data.get("controls"), list) else []:
                if isinstance(c, dict):
                    controls.append(InventoryControl(
                        tag=str(c.get("tag", ""))[:20], type=str(c.get("type", ""))[:20],
                        label=str(c.get("label", ""))[:120], in_form=bool(c.get("in_form", True)),
                        inline_submit=bool(c.get("inline_submit", True)),
                        form=int(c["form"]) if isinstance(c.get("form"), int) else -1,
                        handlers=h if (h := c.get("handlers")) in {"none", "safe", "submits"} else "unknown"))
            out.controls = controls
        elif m.group(1) == "BARRIER":
            out.barrier.append({"armed": data.get("armed") is True, "path": str(data.get("path", ""))[:300],
                                "t": data.get("t")})
        elif m.group(1) == "BLOCKED":
            out.blocked.append({"how": str(data.get("how", ""))[:60], "detail": str(data.get("detail", ""))[:200],
                                "path": str(data.get("path", ""))[:300], "t": data.get("t")})
        elif m.group(1) == "REC":
            event = {k: data.get(k) for k in ("type", "role", "label", "path", "t", "redacted", "value")}
            # Defence in depth: never keep a value for anything that looks sensitive.
            if event.get("redacted") or SENSITIVE_WORDS.search(str(event.get("label") or "")):
                event["redacted"] = True
                event["value"] = ""
            out.actions.append(event)
    return out


def newer(before: list[dict], after: list[dict]) -> list[dict]:
    """What ``after`` has that ``before`` didn't. The browser drops a tab's oldest lines, so counting them would miss new ones."""
    seen = [json.dumps(e, sort_keys=True, default=str) for e in before]
    out = []
    for e in after:
        key = json.dumps(e, sort_keys=True, default=str)
        if key in seen:
            seen.remove(key)
        else:
            out.append(e)
    return out


def actions_between(events: HarnessEvents, start_ms: int, end_ms: int) -> list[dict]:
    return [a for a in events.actions if isinstance(a.get("t"), (int, float)) and start_ms <= a["t"] <= end_ms]
