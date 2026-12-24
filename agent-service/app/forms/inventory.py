"""Use the harness's field inventory where the accessibility snapshot is blind.

The snapshot has no input type, name or autocomplete, and it shows a file
input as a button. The inventory has those, but no element refs. We join the
two only where the match is unambiguous.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import re

from app.browser.observer import InventoryField
from app.browser.policy import looks_like_submit
from app.browser.snapshot import FormField, PageSnapshot
from app.forms.classifier import normalize_label
from app.forms.planner import Hint
from app.profile.models import FactKey

_AUTOCOMPLETE = {
    "email": FactKey.EMAIL, "tel": FactKey.PHONE, "tel-national": FactKey.PHONE, "name": FactKey.FULL_NAME,
    "given-name": FactKey.FIRST_NAME, "family-name": FactKey.LAST_NAME, "organization": FactKey.CURRENT_COMPANY,
    "organization-title": FactKey.CURRENT_TITLE, "address-level2": FactKey.CURRENT_CITY, "bday": FactKey.DATE_OF_BIRTH,
}
_TYPES = {"email": FactKey.EMAIL, "tel": FactKey.PHONE}
_NAMES = {"email": FactKey.EMAIL, "phone": FactKey.PHONE, "mobile": FactKey.PHONE, "first_name": FactKey.FIRST_NAME,
          "firstname": FactKey.FIRST_NAME, "last_name": FactKey.LAST_NAME, "lastname": FactKey.LAST_NAME,
          "full_name": FactKey.FULL_NAME, "fullname": FactKey.FULL_NAME, "linkedin": FactKey.LINKEDIN_URL,
          "github": FactKey.GITHUB_URL}
_SENSITIVE_AUTOCOMPLETE = ("password", "one-time-code", "cc-")


def _key_for(inv: InventoryField) -> Hint | None:
    if inv.type == "password" or any(inv.autocomplete.startswith(p) or p in inv.autocomplete
                                     for p in _SENSITIVE_AUTOCOMPLETE):
        return "user_only"
    if inv.autocomplete in _AUTOCOMPLETE:
        return _AUTOCOMPLETE[inv.autocomplete]
    if inv.type in _TYPES:
        return _TYPES[inv.type]
    return _NAMES.get(inv.name.lower()) or _NAMES.get(inv.id.lower())


def hints_from_inventory(fields: list[FormField], inventory: list[InventoryField]) -> dict[str, Hint]:
    """Hints for unlabelled snapshot fields, only when the pairing is one-to-one."""
    hints: dict[str, Hint] = {}
    by_label = {}
    for inv in inventory:
        if inv.label:
            by_label.setdefault((inv.role, normalize_label(inv.label)), []).append(inv)
    for f in fields:
        if f.label:
            same = by_label.get((f.role, normalize_label(f.label)), [])
            if len(same) == 1 and (key := _key_for(same[0])) == "user_only":
                hints[f.ref] = key  # a labelled field the inventory reveals to be a password/OTP
    unlabeled_snap = [f for f in fields if not f.label and not f.placeholder]
    unlabeled_inv = [i for i in inventory if not i.label and not i.disabled and i.type != "file"]
    for role in {f.role for f in unlabeled_snap}:
        snap_r = [f for f in unlabeled_snap if f.role == role]
        inv_r = [i for i in unlabeled_inv if i.role == role]
        if len(snap_r) == 1 and len(inv_r) == 1 and (key := _key_for(inv_r[0])):
            hints[snap_r[0].ref] = key
    return hints


def with_markers(fields: list[FormField], inventory: list[InventoryField]) -> list[FormField]:
    """Give each field the nearest heading or bold line above it, as the harness saw it in the page.

    The snapshot only knows real headings; "Emergency contact" set in bold is plain text
    there, so the applicant's name went into the contact's Name box. Only a field that
    pairs one-to-one with the inventory (same role and label) takes the marker.
    """
    by_label: dict[tuple[str, str], list[InventoryField]] = {}
    for inv in inventory:
        if inv.label:
            by_label.setdefault((inv.role, normalize_label(inv.label)), []).append(inv)
    out = []
    for f in fields:
        same = by_label.get((f.role, normalize_label(f.label)), []) if f.label else []
        out.append(replace(f, heading=same[0].marker) if len(same) == 1 and same[0].marker else f)
    return out


@dataclass(frozen=True, slots=True)
class UploadControl:
    ref: str
    label: str
    accept: str
    chosen: tuple[str, ...]
    openers: tuple[str, ...] = ()  # buttons that open the same chooser, tried first: the input itself is often invisible
    hidden: bool = False  # it is invisible and the form itself doesn't send it: that it holds a file doesn't mean that the page took it


def _section_of(snap: PageSnapshot) -> dict[str, str]:
    """ref -> name of the nearest enclosing named group/region, for every node."""
    out: dict[str, str] = {}

    def visit(node, section: str) -> None:
        if node.role in {"group", "region", "form", "dialog"} and node.name:
            section = node.name
        if node.ref:
            out[node.ref] = section
        for c in node.children:
            visit(c, section)

    for root in snap.roots:
        visit(root, "")
    return out


_RESUME_WORDS = re.compile(r"\b(resume|cv|curriculum vitae)\b", re.I)


_OPENS_CHOOSER = re.compile(r"^(attach|upload|browse|choose|select|add)\b(?!.*\b(dropbox|drive|onedrive|link|url)\b)", re.I)
_OTHER_FILE = re.compile(r"\b(cover letter|covering letter|transcripts?|certificates?|photo|picture|portfolio|id proof|"
                         r"mark ?sheets?|references?|other|additional|supporting)\b", re.I)


def resume_controls(controls: list[UploadControl]) -> list[UploadControl]:
    """The boxes the resume may go in: the one named resume or CV, else the ones that don't name another document.

    A box for a cover letter never takes the resume, also when it is the only one left because
    the resume box was replaced by the file's name.
    """
    named = [c for c in controls if _RESUME_WORDS.search(c.label)]
    return named or [c for c in controls if not _OTHER_FILE.search(c.label)]


def upload_controls(snap: PageSnapshot, inventory: list[InventoryField]) -> list[UploadControl]:
    """File inputs, as snapshot buttons (the snapshot shows a file input as a button).

    With the harness inventory: match by accessible name; when the name is
    shared ("Attach" on both a styled button and the file input), match inside
    the input's group. Either button opens the same file chooser, but a real click
    on the input fails when the page hides it behind the styled one, so that one is
    tried first. Without the
    inventory (MCP started without the init script), fall back to buttons
    whose name or group says resume or CV; their upload can't be verified.
    """
    buttons = [n for n in snap.nodes() if n.role == "button" and n.ref and not looks_like_submit(n.name)]
    sections = _section_of(snap)
    in_group = lambda b, inv: bool(inv.group) and normalize_label(sections.get(b.ref, "")) == normalize_label(inv.group)  # noqa: E731
    out: list[UploadControl] = []
    files = [i for i in inventory if i.type == "file" and not i.disabled]
    for inv in files:
        name = normalize_label(inv.label)
        matches = [b for b in buttons if normalize_label(b.name) == name] if name else []
        if len(matches) > 1 and inv.group:
            matches = [b for b in matches if in_group(b, inv)]
            matches = matches[-1:]  # both open the same chooser; the input comes after its styled button
        if len(matches) == 1:
            label = inv.group if inv.group and not _RESUME_WORDS.search(inv.label) else inv.label
            openers = tuple(b.ref for b in buttons if b.ref != matches[0].ref and in_group(b, inv) and
                            _OPENS_CHOOSER.search(b.name))[:2]
            out.append(UploadControl(matches[0].ref, label, inv.accept, tuple(inv.files or ()), openers, inv.hidden))
    if not files:
        for b in buttons:
            section = sections.get(b.ref, "")
            if _RESUME_WORDS.search(b.name) or _RESUME_WORDS.search(section):
                out.append(UploadControl(b.ref, section or b.name, "", ()))
                break
    return out
