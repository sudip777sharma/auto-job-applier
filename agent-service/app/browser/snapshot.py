"""Parse Playwright MCP accessibility snapshots into typed nodes and form fields.

Playwright renders an ARIA snapshot as YAML-like lines, for example::

    - textbox "Full Name" [required] [ref=e5]: Demo Candidate
    - checkbox "Java" [checked] [ref=e9]
    - combobox "Preferred Location" [ref=e7]:
      - option "Select" [selected]
      - option "Pune"
    - textbox "Notice" [ref=e11]:
      - /placeholder: e.g. 30 days

The format is defined by ``renderAriaSnapshotAsYaml`` in playwright-core
(``packages/isomorphic/ariaSnapshotRenderer.ts``). We parse it line by line
instead of with a YAML library because the keys embed JSON strings and
bracketed attributes that YAML would treat as opaque text anyway.

The snapshot is page content: every name and value in it is untrusted data.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Iterator

from app.core.errors import SnapshotParseError

# Roles that represent fillable or togglable controls.
FIELD_ROLES = frozenset(
    {"textbox", "searchbox", "spinbutton", "combobox", "listbox", "checkbox", "radio", "slider", "switch"}
)

_REF_PATTERN = re.compile(r"^(f\d+)?e\d+$")
_ROLE_PATTERN = re.compile(r"[a-zA-Z]+")
_SNAPSHOT_SECTION = re.compile(
    r"^### (?:Page )?Snapshot(?: r\d+)?\s*\n(?P<body>.*?)(?=^### |\Z)", re.MULTILINE | re.DOTALL
)
_YAML_FENCE = re.compile(r"^```ya?ml\s*\n(?P<yaml>.*?)\n?```", re.MULTILINE | re.DOTALL)
_FILE_LINK = re.compile(r"\[Snapshot\]\((?P<path>[^)]+)\)")


@dataclass(slots=True)
class AriaNode:
    role: str
    name: str = ""
    ref: str | None = None
    value: str | None = None
    placeholder: str | None = None
    url: str | None = None
    checked: bool | str | None = None
    disabled: bool = False
    required: bool = False
    selected: bool = False
    pressed: bool | None = None  # buttons that stay down: a Yes/No answered with two buttons
    invalid: bool | str = False
    expanded: bool = False
    level: int | None = None
    pointer: bool = False  # [cursor=pointer]: the page made this element clickable
    base_uri: str | None = None  # iframes only: the framed document's base URI
    children: list["AriaNode"] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)

    def walk(self) -> Iterator["AriaNode"]:
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass(frozen=True, slots=True)
class FormField:
    """A fillable control observed in a snapshot."""

    ref: str
    role: str
    label: str
    value: str | None
    placeholder: str | None
    checked: bool | str | None
    disabled: bool
    required: bool
    invalid: bool
    options: tuple[str, ...] = ()
    group: str | None = None  # name of the enclosing radiogroup/group, if any
    section: str | None = None  # nearest named group/region/form/dialog that is not a radiogroup
    heading: str | None = None  # nearest preceding heading in document order (a section without a named group)
    display: str | None = None  # custom dropdowns: the value shown beside an input that itself stays empty
    landmark: str | None = None  # enclosing page landmark (contentinfo, navigation...) outside the main content
    frame_url: str | None = None  # base URI of the enclosing iframe ("" if unknown); None on the top page
    button: bool = False  # a Yes or a No that is a button: clicked, not ticked

    @property
    def is_toggle(self) -> bool:
        return self.role in {"checkbox", "radio", "switch"}

    @property
    def is_choice(self) -> bool:
        return self.role in {"combobox", "listbox"} and bool(self.options)


@dataclass(slots=True)
class PageSnapshot:
    url: str | None
    title: str | None
    roots: list[AriaNode]
    raw: str

    def nodes(self) -> Iterator[AriaNode]:
        for root in self.roots:
            yield from root.walk()

    def by_ref(self, ref: str) -> AriaNode | None:
        return next((n for n in self.nodes() if n.ref == ref), None)

    def parent_of(self, ref: str) -> AriaNode | None:
        for n in self.nodes():
            if any(c.ref == ref for c in n.children):
                return n
        return None

    def headings(self) -> list[str]:
        return [n.name or n.value or " ".join(n.texts) for n in self.nodes() if n.role == "heading"]

    def text_content(self) -> str:
        """All visible names and text, joined; used for job-description analysis."""
        parts: list[str] = []
        for node in self.nodes():
            if node.name:
                parts.append(node.name)
            parts.extend(node.texts)
            if node.value and node.role not in FIELD_ROLES:
                parts.append(node.value)
        return "\n".join(parts)

    def form_fields(self) -> list[FormField]:
        fields: list[FormField] = []
        walk = _Walk()  # one document-order walk across all roots, so a heading carries to later roots
        for i, root in enumerate(self.roots):
            _collect_fields(root, _Ctx(), fields, [(self.roots[:i], [])], self.roots[i + 1:], walk)
        return fields

    def frame_url_of(self, ref: str) -> tuple[bool, str | None]:
        """(inside an iframe?, that iframe's base URI). Frame refs look like ``f1e5``."""
        def find(nodes: list[AriaNode], frame: tuple[bool, str | None]) -> tuple[bool, str | None] | None:
            for n in nodes:
                if n.ref == ref:
                    return frame
                inner = (True, n.base_uri) if n.role == "iframe" else frame
                hit = find(n.children, inner)
                if hit is not None:
                    return hit
            return None

        return find(self.roots, (False, None)) or (bool(re.match(r"^f\d+", ref)), None)


_SECTION_ROLES = frozenset({"group", "region", "form", "dialog"})


@dataclass(frozen=True, slots=True)
class _Ctx:
    group: str | None = None
    section: str | None = None
    in_frame: bool = False
    frame_url: str | None = None


_REQUIRED_WORDS = re.compile(r"\(required\)|\brequired\b", re.I)


_STAR = re.compile(r"[*\u2731\uff0a]")  # Lever marks a required box with a heavy asterisk


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*\u2731\uff0a:]", " ", text or "")).strip().lower()


def _without_star(text: str) -> str:
    return _STAR.sub("", text).strip()


def _marks_required(text: str, label: str) -> bool:
    """True when ``text`` is the field's visible label with a required marker (``*`` or "required")."""
    if not text or not (_STAR.search(text) or _REQUIRED_WORDS.search(text)):
        return False
    stripped = _norm(_REQUIRED_WORDS.sub(" ", text))
    return not label or stripped == _norm(label) or stripped.startswith(_norm(label))


def _plain_texts(nodes: list[AriaNode]) -> list[str]:
    """Visible text of non-interactive nodes (labels, spans), including their non-interactive descendants."""
    out: list[str] = []
    for n in nodes:
        if n.role in FIELD_ROLES or n.role in {"button", "link", "option", "listbox"}:
            continue
        out.extend(x for x in (n.name, n.value, *n.texts) if x)
        out.extend(_plain_texts(n.children))
    return out


def _required(node: AriaNode, levels: list[tuple[list[AriaNode], list[str]]]) -> bool:
    """[required], an asterisk in the name, or the label text with a marker near the control.

    Portals often mark a field only with "First Name*" in a span beside an
    input whose accessible name is "First Name". Greenhouse puts that span a
    few levels up, beside the box that wraps the input, so the earlier
    siblings of the nearest ancestors count too. The marker must repeat the
    field's own label, so a neighbour's asterisk is never borrowed.
    """
    if node.required or _marks_required(node.name, ""):
        return True
    if not node.name:
        return False
    for before, parent_texts in levels:
        nearby = list(parent_texts) + _plain_texts(before[-2:])
        if any(_marks_required(t, node.name) for t in nearby):
            return True
    return False


# What a box is called when its question is only loose text above it: nothing, or its hint.
_NO_NAME = re.compile(r"^(?:(?:please )?(?:type|enter|write|add) (?:your |an? )?(?:response|answer|here|text)(?: here)?|your (?:answer|response)|"
                      r"start typing|type to search|search|(?:please )?(?:select|choose)(?: (?:one|an option))?)?[\s.\u2026]*$", re.I)
_LONGEST_QUESTION = 600


def _holds_field(node: AriaNode) -> bool:
    return any(n.role in FIELD_ROLES or n.role in {"button", "heading"} for n in node.walk())


def _says(node: AriaNode) -> str:
    return re.sub(r"\s+", " ", " ".join(_plain_texts([node]))).strip()


def _question_above(node: AriaNode, levels: list[tuple[list[AriaNode], list[str]]]) -> str | None:
    """The loose text right above a box, or above a list of choices, when the page doesn't tie the two together.

    Lever writes its companies' own questions that way: the text, and beside it a box named only "Type your
    response", or a list of radio buttons. Only text that directly precedes counts: with another control in
    between, the text belongs to that one. Choices can have a title and a line of explanation above them.
    """
    choice = node.role in {"radio", "checkbox", "button"}
    for before, loose in levels[:6]:
        before = list(before)
        while choice and before and any(n.role == node.role for n in before[-1].walk()):
            before.pop()  # the choices before this one
        if not before:
            continue
        near = before[-1]
        if _holds_field(near):
            return None
        text = _says(near)
        if not text or (choice and _norm(text) == _norm(node.name)) or not re.search(r"[^\W\d_]", text):
            continue
        title = _says(before[-2]) if len(before) > 1 and not _holds_field(before[-2]) else (loose[0] if loose else "")
        if choice and title and _norm(title) != _norm(node.name) and len(title) <= 200:
            text = f"{title.rstrip(' .:')}: {text}" if len(title) + len(text) <= 400 else title
        return text if len(text) <= _LONGEST_QUESTION else None
    return None


def _is_yes_no(node: AriaNode) -> bool:
    """Two buttons, Yes and No, and nothing else: how Ashby asks a yes-or-no question."""
    return sorted(_norm(c.name) for c in node.children if c.role == "button") == ["no", "yes"] and \
        all(c.role == "button" and c.ref for c in node.children)


_PLACEHOLDERS = {"", "select", "select...", "select …", "choose", "choose...", "please select", "select one", "--",
                 "search", "type to search", "start typing", "select an option", "choose an option", "please choose",
                 "select...", "none selected", "no option selected"}


def _display(node: AriaNode, levels: list[tuple[list[AriaNode], list[str]]], siblings_after: list[AriaNode]) -> str | None:
    """The value a custom dropdown shows next to its (empty) input, e.g. react-select's single-value div."""
    if node.role != "combobox" or (node.value or "").strip() or any(c.role == "option" for c in node.children):
        return None
    if not levels:
        return None
    before, _ = levels[0]
    label = _norm(node.name)
    for text in _plain_texts([*before, *siblings_after]):
        t = text.strip()
        if _norm(t).rstrip(".…") in _PLACEHOLDERS or _norm(t) == label or _marks_required(t, node.name):
            continue
        return t
    return None


def field_keys(fields: list["FormField"], step: str = "") -> dict[str, str]:
    """A stable identity per field: step, frame, section, group, role, label and position.

    Refs change when a page re-renders a control, and restart on every new
    page; this key does neither. ``step`` (the page's path and first heading)
    keeps "Reason for leaving" on the current-job step apart from the same
    label on the previous-job step.
    """
    seen: dict[tuple, int] = {}
    keys: dict[str, str] = {}
    for f in fields:
        base = (step, f.frame_url or "", f.section or "", f.group or "", f.role, _norm(f.label))
        n = seen.get(base, 0)
        seen[base] = n + 1
        keys[f.ref] = "|".join((*base, str(n)))
    return keys


_LANDMARKS = frozenset({"contentinfo", "banner", "navigation", "complementary", "search"})


@dataclass(slots=True)
class _Walk:
    heading: str | None = None  # updated in document order


def _collect_fields(node: AriaNode, ctx: _Ctx, out: list[FormField], levels: list | None = None,
                    after: list[AriaNode] | None = None, walk: _Walk | None = None,
                    landmark: str | None = None) -> None:
    walk = walk or _Walk()
    levels = levels or []
    if node.role == "heading":
        walk.heading = node.name or node.value or " ".join(node.texts) or walk.heading
    if node.role in _LANDMARKS:
        landmark = node.role
    if node.role in {"radiogroup", "group"} and node.name:
        ctx = _Ctx(node.name, ctx.section, ctx.in_frame, ctx.frame_url)
    if node.role in _SECTION_ROLES and node.name:
        ctx = _Ctx(ctx.group, node.name, ctx.in_frame, ctx.frame_url)
    if node.role == "iframe":
        # Only the frame's own URI counts; None means "inside a frame we can't place".
        ctx = _Ctx(None, None, True, node.base_uri)
    group = ctx.group
    if node.role in FIELD_ROLES and node.ref:
        options = tuple(c.name for c in node.children if c.role == "option" and c.name)
        value = node.value
        if node.role in {"combobox", "listbox"} and options:
            chosen = [c.name for c in node.children if c.role == "option" and c.selected]
            value = chosen[0] if chosen else value
        label, required = node.name, _required(node, levels[:4])
        if node.role in {"radio", "checkbox"}:
            if group is None and (asked := _question_above(node, levels)):
                group = _without_star(asked)
                required = required or bool(_STAR.search(asked))
        elif _NO_NAME.match(label.strip()) and (asked := _question_above(node, levels)):
            label, required = _without_star(asked), required or _marks_required(asked, "")
        out.append(
            FormField(
                ref=node.ref,
                role=node.role,
                label=label,
                value=value,
                placeholder=node.placeholder,
                # The renderer only prints [checked] when true, so absent means unchecked.
                checked=node.checked if node.checked is not None else (False if node.role in {"checkbox", "radio", "switch"} else None),
                disabled=node.disabled,
                required=required,
                invalid=bool(node.invalid),
                options=options,
                group=group,
                section=ctx.section,
                frame_url=(ctx.frame_url or "") if ctx.in_frame else None,
                heading=walk.heading,
                display=_display(node, levels, after or []),
                landmark=landmark,
            )
        )
    if _is_yes_no(node):
        for i, child in enumerate(node.children):
            asked = group or _question_above(child, [(node.children[:i], node.texts), *levels])
            if asked:
                out.append(FormField(ref=child.ref, role="radio", label=child.name, value=None, placeholder=None, checked=child.pressed is True,
                                     disabled=child.disabled, required=bool(_STAR.search(asked)), invalid=False, group=_without_star(asked),
                                     section=ctx.section, frame_url=(ctx.frame_url or "") if ctx.in_frame else None,
                                     heading=walk.heading, landmark=landmark, button=True))
        return
    for i, child in enumerate(node.children):
        _collect_fields(child, ctx, out, [(node.children[:i], node.texts), *levels], node.children[i + 1:], walk,
                        landmark)


def extract_snapshot_yaml(tool_text: str) -> str:
    """Pull the YAML body out of a Playwright MCP tool response.

    Raises SnapshotParseError when the response has no inline snapshot, for
    example when the server was started with snapshots written to files.
    """
    section = _SNAPSHOT_SECTION.search(tool_text)
    body = section.group("body") if section else tool_text
    if _FILE_LINK.search(body) and not _YAML_FENCE.search(body):
        raise SnapshotParseError(
            "MCP returned the snapshot as a file link, not inline. Start the server without file snapshots.",
            detail={"section": body[:200]},
        )
    fence = _YAML_FENCE.search(body)
    if fence:
        return fence.group("yaml")
    if section is None:
        stripped = tool_text.strip()
        if stripped.startswith("- "):
            return stripped
        raise SnapshotParseError("No snapshot section found in MCP response.", detail={"head": tool_text[:200]})
    return body.strip()


def _page_meta(tool_text: str) -> tuple[str | None, str | None]:
    url = re.search(r"^- Page URL: (?P<v>.+)$", tool_text, re.MULTILINE)
    title = re.search(r"^- Page Title: (?P<v>.*)$", tool_text, re.MULTILINE)
    return (url.group("v").strip() if url else None, title.group("v").strip() if title else None)


def parse_tool_response(tool_text: str) -> PageSnapshot:
    yaml_text = extract_snapshot_yaml(tool_text)
    url, title = _page_meta(tool_text)
    return PageSnapshot(url=url, title=title, roots=parse_aria_yaml(yaml_text), raw=yaml_text)


def parse_aria_yaml(text: str) -> list[AriaNode]:
    """Parse ARIA snapshot YAML into a forest of nodes."""
    roots: list[AriaNode] = []
    # Stack of (indent, node). A node's children are lines indented deeper.
    stack: list[tuple[int, AriaNode]] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        if not raw_line.strip():
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        line = raw_line.strip()
        if not line.startswith("- "):
            raise SnapshotParseError(f"Line {line_no} is not a sequence item", detail={"line": raw_line})
        item = line[2:]
        while stack and stack[-1][0] >= indent:
            stack.pop()
        parent = stack[-1][1] if stack else None

        if item.startswith("text:"):
            if parent is not None:
                parent.texts.append(_yaml_scalar(item[len("text:"):].strip()))
            continue
        if item.startswith("/"):
            if parent is None:
                raise SnapshotParseError(f"Line {line_no}: property without a parent", detail={"line": raw_line})
            prop, _, rest = item[1:].partition(":")
            value = _yaml_scalar(rest.strip())
            if prop == "placeholder":
                parent.placeholder = value
            elif prop == "url":
                parent.url = value
            elif prop == "baseURI":
                parent.base_uri = value
            continue

        node = _parse_key_line(item, line_no)
        if parent is None:
            roots.append(node)
        else:
            parent.children.append(node)
        stack.append((indent, node))

    for root in roots:
        for node in root.walk():
            if node.value is None and node.texts and node.role in FIELD_ROLES:
                node.value = " ".join(node.texts)
    return roots


def _parse_key_line(item: str, line_no: int) -> AriaNode:
    key, value = _split_key_value(item, line_no)
    match = _ROLE_PATTERN.match(key)
    if not match:
        raise SnapshotParseError(f"Line {line_no}: missing role", detail={"item": item})
    node = AriaNode(role=match.group(0))
    pos = match.end()
    rest = key[pos:].lstrip()
    if rest.startswith('"'):
        try:
            name, consumed = json.JSONDecoder().raw_decode(rest)
        except json.JSONDecodeError as exc:
            raise SnapshotParseError(f"Line {line_no}: bad accessible name", detail={"item": item}) from exc
        node.name = str(name)
        rest = rest[consumed:].lstrip()
    elif rest.startswith("/"):
        # Regex names only appear in snapshots written for assertions; keep raw.
        end = rest.find("/", 1)
        node.name = rest[1:end] if end > 0 else rest[1:]
        rest = rest[end + 1 :].lstrip() if end > 0 else ""
    for attr, attr_value in re.findall(r"\[([a-zA-Z-]+)(?:=([^\]\s]+))?\]", rest):
        _apply_attribute(node, attr, attr_value or "true")
    if value is not None:
        node.value = value
    return node


def _split_key_value(item: str, line_no: int) -> tuple[str, str | None]:
    """Split ``key: value`` where the key may be YAML single-quoted."""
    if item.startswith("'"):
        i, chars = 1, []
        while i < len(item):
            ch = item[i]
            if ch == "'":
                if i + 1 < len(item) and item[i + 1] == "'":
                    chars.append("'")
                    i += 2
                    continue
                break
            chars.append(ch)
            i += 1
        else:
            raise SnapshotParseError(f"Line {line_no}: unterminated quoted key", detail={"item": item})
        key, tail = "".join(chars), item[i + 1 :]
    else:
        # The key ends at the first ':' outside a JSON string and outside brackets.
        in_string = escaped = False
        depth = 0
        split_at = None
        for i, ch in enumerate(item):
            if in_string:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth = max(0, depth - 1)
            elif ch == ":" and depth == 0:
                split_at = i
                break
        if split_at is None:
            return item, None
        key, tail = item[:split_at], item[split_at:]
    tail = tail.strip()
    if not tail:
        return key, None
    if not tail.startswith(":"):
        raise SnapshotParseError(f"Line {line_no}: unexpected text after key", detail={"item": item})
    value = tail[1:].strip()
    return key, (_yaml_scalar(value) if value else None)


def _yaml_scalar(text: str) -> str:
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        # Playwright escapes control characters as \xNN, which JSON does not accept.
        jsonish = re.sub(r"\\x([0-9a-fA-F]{2})", r"\\u00\1", text)
        try:
            return str(json.loads(jsonish))
        except json.JSONDecodeError:
            return text[1:-1]
    if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
        return text[1:-1].replace("''", "'")
    return text


def _apply_attribute(node: AriaNode, attr: str, value: str) -> None:
    if attr == "ref":
        if not _REF_PATTERN.match(value):
            raise SnapshotParseError("Invalid element ref", detail={"ref": value})
        node.ref = value
    elif attr == "checked":
        node.checked = True if value == "true" else False if value == "false" else value
    elif attr == "disabled":
        node.disabled = value == "true"
    elif attr == "required":
        node.required = value == "true"
    elif attr == "selected":
        node.selected = value == "true"
    elif attr == "expanded":
        node.expanded = value == "true"
    elif attr == "invalid":
        node.invalid = True if value == "true" else value
    elif attr == "level":
        node.level = int(value) if value.isdigit() else None
    elif attr == "cursor":
        node.pointer = value == "pointer"
    elif attr == "pressed":
        node.pressed = value == "true"
    # active, box, aria-hidden: not needed for form filling.
