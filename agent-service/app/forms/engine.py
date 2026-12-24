"""Observe -> plan -> batch fill -> verify, with one bounded retry."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field, replace

from urllib.parse import urlsplit

from app.browser.gateway import BrowserGateway
from app.browser.policy import host_allowed
from app.browser.snapshot import FIELD_ROLES, FormField, PageSnapshot
from app.core.errors import DomainNotApproved, PolicyViolation, ToolCallFailed
from app.browser.observer import InventoryField, parse_console
from app.forms.classifier import normalize_label
from app.forms.inventory import with_markers
from app.forms.choices import match_option
from app.forms.planner import FillAction, FillPlan, Hint, JobContext, build_plan
from app.forms.verify import Mismatch, verify_fill
from app.matching.places import is_place, other_names, pick_city
from app.profile.models import CandidateProfile, FactKey


@dataclass(slots=True)
class FillReport:
    plan: FillPlan
    filled: list[FillAction] = field(default_factory=list)
    mismatches: list[Mismatch] = field(default_factory=list)
    snapshot: PageSnapshot | None = None
    browser_calls: int = 0
    llm_calls: int = 0  # the deterministic path makes none; kept so benchmarks can prove it
    seconds: float = 0.0
    fill_error: str | None = None
    field_errors: dict[str, str] = field(default_factory=dict)
    choices: dict[str, tuple[str, ...]] = field(default_factory=dict)  # ref -> what a dropdown offered when it was opened


_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\[[0-9;]*m")
_REFUSALS = [
    (re.compile(r"Cannot type text into input\[type=number\]|not a valid number|input\[type=number\]", re.I),
     "the box only takes a number"),
    (re.compile(r"Malformed value|invalid (date|time|value)", re.I), "the page didn't accept this format"),
    (re.compile(r"not (an? )?<?(input|textarea|select)|is not editable|element is disabled|readonly", re.I),
     "the field can't be typed into"),
    (re.compile(r"Timeout|timed out", re.I), "the page didn't respond in time"),
]


def plain_refusal(error: str, value: str) -> str:
    """Words for the user when a page refuses a value, instead of Playwright's error and call log."""
    text = _ANSI.sub("", error)
    for pattern, words in _REFUSALS:
        if pattern.search(text):
            return f"the page refused {value!r}: {words}"
    return f"the page refused {value!r}"


def frame_host(f: FormField) -> str | None:
    return (urlsplit(f.frame_url).hostname or "").lower() if f.frame_url else None


def usable_fields(snap: PageSnapshot, allowed_hosts: frozenset[str]) -> tuple[list[FormField], list[FormField]]:
    """Split fields into those we may fill and those inside frames from hosts the user hasn't approved.

    Raises when the page's only form fields sit in such frames, so the user is
    asked to approve the frame's host (or open the form's own page) instead of
    the agent typing candidate data into someone else's document.
    """
    ok: list[FormField] = []
    foreign: list[FormField] = []
    for f in snap.form_fields():
        if f.frame_url is None:
            ok.append(f)
        elif (host := frame_host(f)) and host_allowed(host, allowed_hosts):
            ok.append(f)
        else:
            foreign.append(f)
    # A newsletter box in the footer or a search box in the header is not part of
    # the application: never put candidate details there (unless it's all there is).
    if any(f.landmark is None for f in ok):
        foreign += [f for f in ok if f.landmark is not None]
        ok = [f for f in ok if f.landmark is None]
    if foreign and not ok:
        host = next((frame_host(f) for f in foreign if frame_host(f)), None)
        if host:
            raise DomainNotApproved(f"The form is inside a frame from {host}, which you haven't approved",
                                    detail={"host": host, "url": foreign[0].frame_url})
        raise PolicyViolation("The form is inside a frame whose address the browser doesn't report")
    return ok, foreign


OPTION_WAIT_SECONDS = 3.0
OPTION_POLL_SECONDS = 0.3
SHOWN_WAIT_SECONDS = 2.0  # what was chosen is mostly there at once
OPTION_READ_SECONDS = 1.0  # a list that needs no typing shows at once
STALE_SECONDS = 1.2  # how long the "No options" of the search before may still stand there


def _is_place_box(f: FormField | None, action: FillAction) -> bool:
    """A plain box for a city."""
    return f is not None and f.role in {"textbox", "searchbox", "combobox"} and (action.key is FactKey.CURRENT_CITY or is_place(action.value))


def _is_custom_dropdown(f: FormField | None, action: FillAction) -> bool:
    """A combobox with no options in the snapshot: a text input or div that opens a list (react-select, ATS widgets)."""
    return f is not None and action.field_type == "combobox" and not f.options


async def _fill_native(gateway: BrowserGateway, actions: list[FillAction], report: "FillReport") -> None:
    """One batch call; if the batch fails, one call per field so one bad field can't block the rest.

    Playwright MCP's browser_fill_form stops at the first field that fails,
    so without the fallback every field after a broken widget stays empty.
    """
    if not actions:
        return
    try:
        await gateway.fill_fields([a.to_mcp() for a in actions])
        return
    except ToolCallFailed as exc:
        report.fill_error = str(exc)
    for a in actions:
        try:
            await gateway.fill_fields([a.to_mcp()])
        except ToolCallFailed as exc:
            report.field_errors[a.ref] = plain_refusal(str(exc), a.value)


def _tokens(text: str) -> frozenset[str]:
    return frozenset(re.findall(r"[+\w]+", text.lower()))


_NOTHING_FOUND = re.compile(r"\bno (?:options?|results?|match(?:es)?|cit(?:y|ies)|locations?)\b|\b0 results\b|not found", re.I)
PLACES = frozenset({FactKey.CURRENT_CITY, FactKey.PREFERRED_LOCATIONS})
MAX_OPTIONS = 60  # a longer list (every city, every college) is typed into, not shown


def _name(option) -> str:
    return (option.name or option.value or " ".join(option.texts)).strip()


async def _open_options(gateway: BrowserGateway, *, wait: float = OPTION_WAIT_SECONDS) -> list:
    """The options an open dropdown shows. Menus that ask a server fill a moment later, so poll."""
    deadline = time.monotonic() + wait
    while True:
        snap = await gateway.snapshot()
        options = [n for n in snap.nodes() if n.role == "option" and n.ref and not n.disabled]
        if options or time.monotonic() >= deadline:
            return options
        await asyncio.sleep(OPTION_POLL_SECONDS)


async def _options_for_typed(gateway: BrowserGateway, before: list[str]) -> list:
    """What a list offers for the text just typed. One that asks its server keeps showing the old choices, or the old
    "No options", for a moment (Greenhouse's schools), so what stood there before isn't taken for the answer at once."""
    started = time.monotonic()
    deadline = started + OPTION_WAIT_SECONDS
    while True:
        snap = await gateway.snapshot()
        options = [n for n in snap.nodes() if n.role == "option" and n.ref and not n.disabled]
        if options and [_name(n) for n in options] != before:
            return options
        now = time.monotonic()
        if now >= deadline or (not options and (before or now - started >= STALE_SECONDS) and _NOTHING_FOUND.search(snap.text_content())):
            return options
        await asyncio.sleep(OPTION_POLL_SECONDS)


_NUMBERED = re.compile(r"^\s*\d+\s*[-.):–]\s*(?=\S)")


async def read_options(gateway: BrowserGateway, ref: str, label: str) -> list[str]:
    """What a dropdown offers: open it, read it, close it, choose nothing. Empty when it can't be read,
    or when its list is only shown for what is typed (a city search)."""
    names: list[str] = []
    try:
        for _ in range(2):  # a menu left open above can swallow the first click as it closes
            await gateway.click(ref, label or "dropdown", quiet=True)
            names = list(dict.fromkeys(x for x in map(_name, await _open_options(gateway, wait=OPTION_READ_SECONDS)) if x))
            await gateway.close_menu()
            if names:
                break
    except (ToolCallFailed, PolicyViolation):
        return []
    return names if len(names) <= MAX_OPTIONS else []


async def _pick_custom_option(gateway: BrowserGateway, action: FillAction,
                              choose=None) -> tuple[bool, str | None, str, tuple[str, ...]]:
    """Open, read the list, pick, verify; type only into a list that has to be searched.
    Returns (ok, observed value, reason, the choices when none matched).

    ``choose`` picks one of the listed choices for a value that isn't written the same way there
    ("60 days" where the list says "2 months"); it returns None rather than guess.
    """
    async def type_in(text: str) -> None:
        await gateway.fill_fields([{"target": action.ref, "name": action.label or action.ref, "type": "textbox",
                                    "value": text}])
    wanted = normalize_label(action.value)

    def pick(options: list) -> list:
        """The one option that says the value, by its words, then by its meaning, then by how it begins."""
        exact = [n for n in options if normalize_label(_name(n)) == wanted]
        if len(exact) == 1:
            return exact
        if len(numbered := [n for n in options if normalize_label(_NUMBERED.sub("", _name(n))) == wanted]) == 1:
            return numbered  # "0 - Other" is Other
        if re.fullmatch(r"\+\d{1,4}", wanted) or re.fullmatch(r"\+\d{1,4}", action.value.strip()):  # a dial code by itself: "India +91"
            return [n for n in options if action.value.strip() in _tokens(_name(n))]
        names = tuple(dict.fromkeys(x for x in map(_name, options) if x))
        if choose and names and (one := choose(names)):
            return [n for n in options if _name(n) == one][:1]
        return exact or [n for n in options if normalize_label(_name(n)).startswith(wanted)]

    # A search through every city shows a list only for what is typed. "What is your preferred location?" is a short list.
    place = action.key is not FactKey.PREFERRED_LOCATIONS and (action.key in PLACES or is_place(action.value))
    try:
        await gateway.click(action.ref, action.label or "dropdown")
        options = [] if place else await _open_options(gateway, wait=OPTION_READ_SECONDS)
        hits = pick(options)
        if len(hits) != 1 and 0 < len(options) <= MAX_OPTIONS:  # the whole list is there, and the value isn't in it
            await gateway.close_menu()
            return False, None, f"{action.value!r} isn't one of the choices; please pick it yourself", tuple(
                dict.fromkeys(x for x in map(_name, options) if x))
        if len(hits) != 1:
            await type_in(action.value)
            options = await _options_for_typed(gateway, [_name(n) for n in options])
    except (ToolCallFailed, PolicyViolation) as exc:
        return False, None, f"couldn't type into this dropdown: {str(exc)[:120]}", ()
    if len(hits) != 1:
        exact = [n for n in options if normalize_label(_name(n)) == wanted]
        if not exact and place:
            # A city search lists the same name in other states, and parts of the city, and may know only one of its names.
            for spelling in ["", *other_names(action.value)[:2]]:
                if spelling:
                    if not options and not _NOTHING_FOUND.search((await gateway.snapshot()).text_content()):
                        break  # the list never came; another spelling won't bring it
                    try:
                        await type_in(spelling)
                    except (ToolCallFailed, PolicyViolation):
                        break
                    options = await _open_options(gateway)
                if city := pick_city(action.value, [_name(n) for n in options]):
                    exact = [n for n in options if _name(n) == city][:1]
                    break
        hits = exact or pick(options)
    if len(hits) != 1 and action.otherwise:  # the list doesn't have it: "Other" is the true answer then
        try:
            await type_in(action.otherwise)
            options = await _options_for_typed(gateway, [_name(n) for n in options])
        except (ToolCallFailed, PolicyViolation):
            options = []
        other = normalize_label(action.otherwise)
        hits = [n for n in options if normalize_label(_NUMBERED.sub("", _name(n))) == other][:1]
    if len(hits) != 1:
        try:  # leave the box as we found it rather than with half-typed text, and look at the whole list
            await type_in("")
            everything = await _open_options(gateway, wait=0)  # emptying the box opens some lists, and a click would close them
            for _ in range(2):
                if everything:
                    break
                await gateway.click(action.ref, action.label or "dropdown")
                everything = await _open_options(gateway, wait=OPTION_READ_SECONDS / 2)
            names = tuple(dict.fromkeys(x for x in map(_name, everything) if x))
            hits = pick(everything)
            if len(hits) != 1:
                await gateway.close_menu()
                why = f"{action.value!r} isn't one of the choices" if names else f"no option matching {action.value!r} appeared"
                return False, None, f"{why}; please pick it yourself", names if len(names) <= MAX_OPTIONS else ()
            options = everything
        except (ToolCallFailed, PolicyViolation) as exc:
            return False, None, f"no option matching {action.value!r} appeared in the dropdown ({str(exc)[:80]})", ()
    picked = _name(hits[0])
    offered = tuple(dict.fromkeys(x for x in map(_name, options) if x))
    offered = offered if len(offered) <= MAX_OPTIONS and not place else ()
    try:
        await gateway.click(hits[0].ref, picked or action.value)
    except (ToolCallFailed, PolicyViolation) as exc:
        return False, None, f"couldn't pick the option: {str(exc)[:120]}", ()
    deadline = time.monotonic() + SHOWN_WAIT_SECONDS
    while True:
        after = await gateway.snapshot()
        if any(n.role == "option" and n.ref for n in after.nodes()):  # "Select all that apply" stays open for the next choice
            await gateway.close_menu()
            after = await gateway.snapshot()
        field = next((f for f in after.form_fields() if f.ref == action.ref), None)
        observed = (field.value or field.display) if field else None
        parent = after.parent_of(action.ref)
        shown = " ".join(parent_texts(parent)) if parent else ""
        if (observed and normalize_label(observed) == normalize_label(picked)) or \
                normalize_label(picked or action.value) in normalize_label(shown):
            return True, observed or picked, "picked from the dropdown", offered
        # A phone's country box shows only "+91" after "India +91" was picked: fine when what it shows is
        # part of the picked option and of no other option in the list.
        seen = _tokens(observed or shown)
        if seen and seen <= _tokens(picked) and not any(seen <= _tokens(_name(n)) for n in options if n.ref != hits[0].ref):
            return True, picked, "picked from the dropdown", offered
        if time.monotonic() > deadline:
            return False, observed, "picked an option but the page doesn't show it as selected", ()
        await asyncio.sleep(OPTION_POLL_SECONDS)  # a place is looked up once more before it is shown


async def _pick_shown_place(gateway: BrowserGateway, action: FillAction) -> tuple[bool, str | None, str]:
    """A box for a city that keeps only what is chosen from the list under it, and is empty again otherwise (Lever).
    That list is plain text on the page, not marked as choices, so it is known by what is new after typing."""
    fields = (await gateway.snapshot()).form_fields()
    at = next((i for i, f in enumerate(fields) if f.ref == action.ref), None)
    if at is None:
        return False, None, "field no longer on the page"

    def box(snap: PageSnapshot) -> FormField | None:
        """The same box, by its place: where the list is part of the label, the box has another ref with every new list."""
        now = snap.form_fields()
        return now[at] if at < len(now) and now[at].role == fields[at].role else None

    why = "the page offered no city by that name; please pick it yourself"
    try:
        for spelling in [action.value, *other_names(action.value)[:2]]:
            snap = await gateway.snapshot()
            before, target = {(n.ref, _name(n)) for n in snap.nodes()}, box(snap)
            if target is None:
                return False, None, "field no longer on the page"
            await gateway.fill_fields([{"target": target.ref, "name": action.label or target.ref, "type": "textbox", "value": spelling}])
            await gateway.wake_search()
            deadline = time.monotonic() + OPTION_WAIT_SECONDS
            hit, offered, same = None, [], 0
            while hit is None and same < 2 and time.monotonic() < deadline and not _NOTHING_FOUND.search(" ".join(offered)):
                await asyncio.sleep(OPTION_POLL_SECONDS)
                new = [n for n in (await gateway.snapshot()).nodes() if n.ref and (n.ref, _name(n)) not in before and n.role not in FIELD_ROLES]
                last, offered = offered, list(dict.fromkeys(filter(None, map(_name, new))))
                same = same + 1 if offered and offered == last else 0  # the list is there and stays without this city: the next spelling
                city = pick_city(action.value, offered)
                hit = next((n for n in new if _name(n) == city), None) if city else None
            if hit is None:
                continue
            await gateway.click(hit.ref, _name(hit))
            field = box(await gateway.snapshot())
            held = (field.value or field.display or "") if field else ""
            if pick_city(action.value, [held]):
                return True, held, "picked from the list under the box"
            why = "picked the city but the page doesn't show it"
    except (ToolCallFailed, PolicyViolation) as exc:
        why = f"couldn't pick the city: {str(exc)[:120]}"
    return False, None, why


async def _press_choices(gateway: BrowserGateway, actions: list[FillAction], report: "FillReport") -> None:
    """Yes or No as two buttons. The page can send nothing while they are pressed."""
    if not actions:
        return
    armed = await gateway.arm_barrier()
    try:
        for a in actions:
            if not armed:
                report.field_errors[a.ref] = "I couldn't make sure that this button sends nothing. Please press it yourself"
                continue
            try:
                await gateway.click(a.ref, a.label or "choice")
            except (ToolCallFailed, PolicyViolation) as exc:
                report.field_errors[a.ref] = f"couldn't press it: {str(exc)[:120]}"
        await gateway.settle(0.3)
    finally:
        await gateway.release_barrier()


def parent_texts(node) -> list[str]:
    out: list[str] = []
    for n in node.walk():
        out.extend(x for x in (n.value if n.role not in {"option"} else None, *n.texts) if x)
    return out


def _chooser(action: FillAction, profile: CandidateProfile):
    """The choice that means the same ("2 months" for 60 days, "No, I am not a veteran" for No)."""
    if action.choose is not None:
        return action.choose
    fact = profile.fillable(action.key) if action.key is not None else None
    return (lambda names: match_option(fact, tuple(names), profile)[0]) if fact is not None else None


async def fill_known_fields(
    gateway: BrowserGateway,
    profile: CandidateProfile,
    extra_actions: list[FillAction] | None = None,
    *,
    hints: dict[str, Hint] | None = None,
    snapshot: PageSnapshot | None = None,
    inventory: list[InventoryField] | None = None,
    max_attempts: int = 2,
    job: JobContext = JobContext(),
    settled: frozenset[str] = frozenset(),
) -> FillReport:
    """Fill what the profile and ``extra_actions`` answer, and see on the page that it is there.

    ``settled``: boxes that still hold what an earlier round put in for the same value. Opening every list again
    takes about a second each, and in a "select all that apply" list it would choose the same thing twice."""
    calls_before = len(gateway.metrics)

    snap = snapshot or await gateway.snapshot()
    fields, _ = usable_fields(snap, gateway.allowed_hosts)
    if inventory is None:
        inventory = parse_console(await gateway.console()).inventory
    # The harness saw headings and bold lines ("Emergency contact") that the snapshot shows as plain text.
    fields = with_markers(fields, inventory)
    plan = build_plan(fields, profile, hints, job)
    extra = list(extra_actions or [])
    extra_refs = {a.ref for a in extra}
    todo = [a for a in plan.actions if a.ref not in extra_refs] + extra
    report = await fill_these(gateway, [a for a in todo if a.ref not in settled], fields, profile, max_attempts=max_attempts)
    report.plan = plan
    report.snapshot = report.snapshot or snap
    report.browser_calls = len(gateway.metrics) - calls_before
    return report


async def fill_these(gateway: BrowserGateway, actions: list[FillAction], fields: list[FormField], profile: CandidateProfile, *,
                     max_attempts: int = 2) -> FillReport:
    """Put exactly these values in, look at the page again, and try once more what isn't there."""
    started = time.perf_counter()
    calls_before = len(gateway.metrics)
    by_ref = {f.ref: f for f in fields}
    pending = list(actions)
    report = FillReport(plan=FillPlan())
    final: list[Mismatch] = []  # what a second try can't fix, from any round

    for _ in range(max_attempts):
        if not pending:
            break
        custom = [a for a in pending if _is_custom_dropdown(by_ref.get(a.ref), a)]
        places = [a for a in pending if a not in custom and _is_place_box(by_ref.get(a.ref), a)]
        native = places + [a for a in pending if a not in custom and a not in places]  # a city box shows what it kept only once it is left
        pressed = [a for a in native if a.ref in by_ref and by_ref[a.ref].button]
        typed = [a for a in native if a not in pressed]
        await _fill_native(gateway, typed, report)
        if typed and typed[-1] in places:
            await gateway.leave_box()
        await _press_choices(gateway, pressed, report)
        for a in custom:  # one at a time, after the batch, each isolated
            ok, observed, why, choices = await _pick_custom_option(gateway, a, _chooser(a, profile))
            if choices:
                report.choices[a.ref] = choices
            if ok:
                report.filled.append(replace(a, value=observed) if observed and (a.key is not None or a.choose is not None or a.otherwise) else a)
            else:
                final.append(Mismatch(a, observed, why, choices))
        snap = await gateway.snapshot()
        mismatches = verify_fill(native, snap.form_fields())
        for m in mismatches:
            if m.action.ref in report.field_errors and m.reason != "field no longer on the page":
                final.append(Mismatch(m.action, m.observed, report.field_errors[m.action.ref]))
        retry = [m for m in mismatches if m.action.ref not in report.field_errors]
        for m in [m for m in retry if not m.observed and m.reason != "field no longer on the page" and _is_place_box(by_ref.get(m.action.ref), m.action)]:
            retry.remove(m)
            ok, observed, why = await _pick_shown_place(gateway, m.action)
            snap = await gateway.snapshot()
            if ok:
                native = [replace(a, value=observed) if a is m.action else a for a in native]
            else:
                final.append(Mismatch(m.action, observed, why))
        bad = {m.action.ref for m in retry} | {m.action.ref for m in final}
        report.filled.extend(a for a in native if a.ref not in bad)
        report.mismatches = retry + final
        report.snapshot = snap
        pending = [m.action for m in retry if m.reason != "field no longer on the page"]

    report.browser_calls = len(gateway.metrics) - calls_before
    report.seconds = time.perf_counter() - started
    return report
