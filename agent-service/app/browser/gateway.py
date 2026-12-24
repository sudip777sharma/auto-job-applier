"""The only path from the agent to the browser.

``BrowserGateway`` wraps a Playwright MCP connection and enforces policy on
every call: tool allowlist, host allowlist, safe upload paths, and a
single-use approval for anything that submits. It also records per-call
latency so benchmarks come from real runs, not guesses.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from app.browser import policy
from app.browser.snapshot import FIELD_ROLES, AriaNode, PageSnapshot, parse_tool_response
from app.core import activity
from app.core.errors import (ApprovalRequired, PageChangedSinceReview, PageDidNotLoad, PausedByUser, PolicyViolation,
                             SubmitAlreadyAttempted, ToolCallFailed, ToolUnavailable)

ARM_KEY, RELEASE_KEY = policy.ARM_KEY, policy.RELEASE_KEY

# Set by the application workflow around each step that may be paused (application_graph.pausable).
# There a pause raises PausedByUser, so the step ends and the workflow asks the user to hand back;
# anywhere else (reading a job page) the next browser call waits until the user hands back.
IN_WORKFLOW: contextvars.ContextVar[bool] = contextvars.ContextVar("aja_in_workflow", default=False)


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    input_schema: dict[str, Any]


class McpToolClient(Protocol):
    async def list_tools(self) -> list[ToolSpec]: ...

    async def call(self, name: str, arguments: dict[str, Any]) -> str: ...


@dataclass(frozen=True, slots=True)
class Approval:
    """Issued by the workflow only after the user approves one submission.

    ``digest`` binds the approval to what the user reviewed: the job heading,
    every field value and the submit control (see ``review_digest``).
    """

    task_id: str
    page_url: str | None
    target_ref: str
    digest: str
    nonce: str = field(default_factory=lambda: uuid.uuid4().hex)


def attached_files(console_text: str) -> list[str]:
    """File names the page's file inputs hold, from the harness inventory (empty without the harness)."""
    from app.browser.observer import parse_console

    return sorted(name for f in parse_console(console_text).inventory if f.type == "file" for name in (f.files or ()))


def review_digest(snap: PageSnapshot, submit_ref: str | None, files: list[str] | None = None) -> str:
    """A fingerprint of everything an approval covers.

    Refs of fields are left out on purpose: a re-render that keeps every
    value gives new refs but the same application. The submit control keeps
    its ref, because Playwright keeps a ref for as long as the element lives.
    """
    submit = snap.by_ref(submit_ref) if submit_ref else None
    body = {
        "url": snap.url,
        "headings": snap.headings(),
        # display: what a custom dropdown shows beside its empty input (react-select and the like)
        "fields": [[f.section, f.label, f.role, f.value, f.display, f.checked, f.frame_url] for f in snap.form_fields()],
        "submit": [submit_ref, submit.role, submit.name or submit.value] if submit else None,
        "files": sorted(files or []),
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


class SubmitLedger:
    """Durable write-ahead record of submit clicks.

    An entry is written and fsynced *before* the click. After a crash the
    workflow finds the entry and never clicks again for that approval; it
    reports the application as possibly submitted and asks the user. Losing
    one real submission is recoverable; sending an application twice is not.
    """

    def __init__(self, directory: Path) -> None:
        self._dir = directory

    def _path(self, task_id: str, nonce: str) -> Path:
        key = hashlib.sha256(f"{task_id}:{nonce}".encode()).hexdigest()[:32]
        return self._dir / f"{key}.json"

    def attempted(self, task_id: str, nonce: str) -> bool:
        return self._path(task_id, nonce).exists()

    def pressed_for(self, task_id: str) -> bool:
        """Was send pressed for this application, under any approval? Unreadable entries count as yes."""
        for path in self._dir.glob("*.json") if self._dir.is_dir() else ():
            try:
                if json.loads(path.read_text(encoding="utf-8")).get("task_id") == task_id:
                    return True
            except (OSError, ValueError):
                return True
        return False

    def begin(self, task_id: str, nonce: str, detail: dict[str, Any]) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        path = self._path(task_id, nonce)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError as exc:
            raise SubmitAlreadyAttempted("A submit was already attempted for this approval",
                                         detail={"task_id": task_id}) from exc
        try:
            os.write(fd, json.dumps({"task_id": task_id, "at": time.time(), **detail}).encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        _fsync_dir(self._dir)


def _fsync_dir(directory: Path) -> None:
    if os.name == "nt":  # Windows cannot open a directory; NTFS journals the create
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@dataclass(slots=True)
class CallMetric:
    tool: str
    seconds: float
    ok: bool


@dataclass(slots=True)
class GatewayConfig:
    allowed_hosts: frozenset[str]
    upload_root: Path
    upload_extensions: frozenset[str]
    upload_max_bytes: int
    timeout_seconds: float = 30.0
    ledger_dir: Path | None = None  # None: <state_dir>/submits from settings


LOADING_TRIES, LOADING_WAIT = 40, 0.3
_LOADING = re.compile(r"\b(?:fetching|loading|please wait|one moment)\b", re.I)
_PAGE_EDGES = frozenset({"contentinfo", "banner", "navigation", "complementary", "search"})


def still_loading(snap: PageSnapshot) -> bool:
    """True while a page shows only its frame: no box to fill, and next to no text or a word like "Loading"."""
    if not (snap.url or "").startswith(("http://", "https://")) or snap.form_fields():
        return False
    words: list[str] = []

    def read(node: AriaNode) -> None:
        if node.role in _PAGE_EDGES:
            return
        words.extend(x for x in (node.name, node.value, *node.texts) if x)
        for child in node.children:
            read(child)

    for root in snap.roots:
        read(root)
    text = " ".join(words)
    return bool(_LOADING.search(text)) and len(text) < 1500 or len(text) < 25


class BrowserGateway:
    def __init__(self, client: McpToolClient, config: GatewayConfig) -> None:
        self._client = client
        self._config = config
        self._tools: dict[str, ToolSpec] = {}
        self._fill_target_key = "target"
        self._click_target_key = "target"
        self._last_snapshot: PageSnapshot | None = None
        if config.ledger_dir is None:
            from app.config import get_settings

            config.ledger_dir = get_settings().state_dir / "submits"
        self.ledger = SubmitLedger(config.ledger_dir)
        self.metrics: list[CallMetric] = []
        self._told = 0
        self._pause_requested = False
        self._handed_back: asyncio.Event | None = None
        self._holding = 0

    def spent(self) -> str:
        """What the browser calls took since the last time this was asked, longest first. For the log."""
        by: dict[str, list[float]] = {}
        for m in self.metrics[self._told:]:
            by.setdefault(m.tool.removeprefix("browser_"), []).append(m.seconds)
        self._told = len(self.metrics)
        return ", ".join(f"{name} {len(took)} x {sum(took):.1f} s" for name, took in sorted(by.items(), key=lambda x: -sum(x[1]))) or "no browser calls"

    # ------------------------------------------------------------------ the user takes control

    @property
    def pause_requested(self) -> bool:
        return self._pause_requested

    def request_pause(self) -> None:
        """The user takes control. Takes effect at the next browser call: a call already running
        finishes, and nothing more happens in the browser until ``hand_back``."""
        self._pause_requested = True
        if self._handed_back is not None:
            self._handed_back.clear()

    def hand_back(self) -> None:
        self._pause_requested = False
        if self._handed_back is not None:
            self._handed_back.set()

    @contextlib.asynccontextmanager
    async def no_pause(self):
        """Steps that must finish once started (press Next and read what it did; the submit click
        after its ledger entry). A pause asked for meanwhile takes effect after them."""
        self._holding += 1
        try:
            yield
        finally:
            self._holding -= 1

    async def _gate(self) -> None:
        if not self._pause_requested or self._holding:
            return
        if IN_WORKFLOW.get():
            raise PausedByUser("you have control of the agent's browser")
        if self._handed_back is None:
            self._handed_back = asyncio.Event()
        while self._pause_requested:
            await self._handed_back.wait()

    # ------------------------------------------------------------------ setup

    async def connect(self) -> None:
        """Discover tools and check that the schemas we depend on are present."""
        specs = await self._client.list_tools()
        offered = {s.name: s for s in specs}
        required = {"browser_navigate", "browser_snapshot", "browser_fill_form", "browser_click"}
        missing = required - offered.keys()
        if missing:
            raise ToolUnavailable(f"MCP server lacks required tools: {sorted(missing)}")
        self._tools = {name: spec for name, spec in offered.items() if name in policy.HARNESS_TOOLS}
        fill_item = offered["browser_fill_form"].input_schema.get("properties", {}).get("fields", {}).get("items", {})
        self._fill_target_key = self._detect_target_key(fill_item, "browser_fill_form")
        self._click_target_key = self._detect_target_key(offered["browser_click"].input_schema, "browser_click")

    @staticmethod
    def _detect_target_key(schema: dict[str, Any], tool: str) -> str:
        # Older Playwright MCP releases call the element reference "ref",
        # newer ones (0.0.88) "target". Read it from the live schema.
        props = schema.get("properties", {})
        for key in ("target", "ref"):
            if key in props:
                return key
        raise ToolUnavailable(f"{tool} schema has neither 'target' nor 'ref'", detail={"schema": schema})

    def set_allowed_hosts(self, hosts: frozenset[str]) -> None:
        """Replace the approved host set (loaded from the domains table)."""
        self._config.allowed_hosts = frozenset(h.lower() for h in hosts)

    @property
    def upload_root(self) -> Path:
        return self._config.upload_root

    @property
    def allowed_hosts(self) -> frozenset[str]:
        return self._config.allowed_hosts

    @property
    def last_snapshot(self) -> PageSnapshot | None:
        return self._last_snapshot

    # ------------------------------------------------------------------ calls

    async def _call(self, name: str, arguments: dict[str, Any]) -> str:
        try:
            return await self._call_once(name, arguments)
        except ToolCallFailed as exc:
            # A click of the user's can leave a file window or a message box open. The browser tool refuses every
            # other call until it is closed, so close it (choosing nothing, agreeing to nothing) and go on.
            said = str((exc.detail or {}).get("response", ""))
            if "modal state" not in said or name in {"browser_file_upload", "browser_handle_dialog"}:
                raise
            if "File chooser" in said:
                await self._call_once("browser_file_upload", {})
            elif "ialog" in said and "browser_handle_dialog" in self._tools:
                await self._call_once("browser_handle_dialog", {"accept": False})
            else:
                raise
            return await self._call_once(name, arguments)

    async def _call_once(self, name: str, arguments: dict[str, Any]) -> str:
        await self._gate()  # between two actions: the user may have taken control
        policy.check_tool(name)
        if name == "browser_press_key" and arguments.get("key") not in policy.KEYS:
            raise PolicyViolation(f"the agent only presses {', '.join(sorted(policy.KEYS))}")
        if name == "browser_tabs" and arguments.get("action") not in {"list", "select"}:
            raise PolicyViolation("the agent only lists tabs and brings one to the front")
        if name not in self._tools:
            raise ToolUnavailable(f"Tool {name} was not offered by the MCP server")
        started = time.perf_counter()
        ok = False
        try:
            text = await asyncio.wait_for(self._client.call(name, arguments), timeout=self._config.timeout_seconds)
            if text.lstrip().startswith("### Error") or "\n### Error\n" in text:
                message = " ".join(text.replace("### Error", "").split())[:300]
                raise ToolCallFailed(f"{name} reported an error: {message}", detail={"response": text[:2000]})
            ok = True
            return text
        except asyncio.TimeoutError as exc:
            raise ToolCallFailed(f"{name} timed out", detail={"timeout": self._config.timeout_seconds}) from exc
        finally:
            self.metrics.append(CallMetric(name, time.perf_counter() - started, ok))

    async def navigate(self, url: str) -> None:
        policy.check_url(url, self._config.allowed_hosts)
        activity.say("Opening the page")
        await self._call("browser_navigate", {"url": url})
        self._last_snapshot = None

    async def snapshot(self) -> PageSnapshot:
        activity.say("Reading the page")
        text = await self._call("browser_snapshot", {})
        snap = parse_tool_response(text)
        if (snap.url or "").startswith(("chrome-error:", "about:neterror")):
            # The browser's own "This site can't be reached" page: the site's page didn't load.
            # Not a site, so the URL policy doesn't apply; the caller tells the user in plain words.
            self._last_snapshot = None
            raise PageDidNotLoad("the site's page didn't load", detail={"url": snap.url})
        if snap.url and snap.url != "about:blank":
            # The page may have redirected somewhere we never approved. A blank page is
            # where a fresh browser starts (after a restart); it is no site.
            policy.check_url(snap.url, self._config.allowed_hosts)
        self._last_snapshot = snap
        return snap

    async def snapshot_when_ready(self) -> PageSnapshot:
        """The page once it has drawn itself: Ashby, for one, shows "Fetching application form" first."""
        snap = await self.snapshot()
        for _ in range(LOADING_TRIES):
            if not still_loading(snap):
                break
            activity.say("Waiting for the page")
            await self.settle(LOADING_WAIT)
            snap = await self.snapshot()
        return snap

    async def console(self) -> str:
        """The page's console lines, the harness's own among them. The browser keeps the last 200 of a tab, so a
        caller that wants to know what is new compares the lines, never their number (see ``newer``)."""
        if "browser_console_messages" not in self._tools:
            return ""
        return await self._call("browser_console_messages", {"level": "info", "all": True})

    async def screenshot(self, filename: str) -> str:
        """Save a screenshot on the machine running MCP; returns the tool's text (it names the file)."""
        return await self._call("browser_take_screenshot", {"filename": filename, "type": "png"})

    async def fill_fields(self, fields: list[dict[str, str]]) -> None:
        """One MCP call for the whole batch. Callers must verify afterwards."""
        if not fields:
            return
        payload = []
        for f in fields:
            item = dict(f)
            ref = item.pop("target")
            item[self._fill_target_key] = ref
            self._refuse_submit_like(ref)
            self._check_frame(ref)
            payload.append(item)
        name = str(fields[0].get("name") or "")
        activity.say(f"Filling {len(fields)} boxes" if len(fields) > 1 else f"Filling: {activity.short(name)}")
        await self._call("browser_fill_form", {"fields": payload})

    async def upload(self, ref: str, label: str, path: str | Path) -> Path:
        """Open the file chooser on ``ref`` and hand it one vetted file.

        Playwright MCP only accepts files while a file chooser is open, so the
        click and the upload are one operation here. Paths are resolved on the
        machine that runs the MCP server.
        """
        safe = policy.check_upload(
            path, self._config.upload_root, self._config.upload_extensions, self._config.upload_max_bytes
        )
        activity.say("Attaching resume")
        await self.click(ref, label, quiet=True)
        await self._call("browser_file_upload", {"paths": [str(safe)]})
        return safe

    async def click(self, ref: str, label: str, *, quiet: bool = False) -> None:
        if not quiet:
            activity.say(f"Choosing: {activity.short(label)}")
        self._refuse_submit_click(ref)
        self._check_frame(ref)
        await self._call("browser_click", {self._click_target_key: ref, "element": label})

    async def close_menu(self) -> None:
        """Close an open dropdown without choosing anything."""
        if "browser_press_key" in self._tools:
            await self._call("browser_press_key", {"key": policy.CLOSE_MENU_KEY})

    async def wake_search(self) -> None:
        """Press End in the box that was just filled: it types nothing, and a page that searches on key presses searches now."""
        if "browser_press_key" in self._tools:
            await self._call("browser_press_key", {"key": policy.SEARCH_KEY})

    async def leave_box(self) -> None:
        """Go out of the box that was filled last. Lever's city box, for one, is emptied by the page only then."""
        if "browser_press_key" in self._tools:
            await self._call("browser_press_key", {"key": policy.LEAVE_KEY})

    async def copy_form(self) -> list[dict[str, Any]]:
        """The form as it stands in the agent's browser: each box by its own name, with its value. Empty without the harness."""
        if "browser_press_key" not in self._tools or "browser_console_messages" not in self._tools:
            return []
        from app.browser.observer import parse_console

        before = parse_console(await self.console()).form
        await self._call("browser_press_key", {"key": policy.COPY_KEY})
        after = parse_console(await self.console()).form
        return after["boxes"] if after and after != before else []

    async def _barrier_events(self) -> list[dict[str, Any]]:
        from app.browser.observer import parse_console

        return parse_console(await self.console()).barrier

    async def arm_barrier(self) -> bool:
        """Press ScrollLock, which only a real key press can send, so the harness stops this page from
        sending anything until it is released. True only when the harness answered."""
        if "browser_press_key" not in self._tools or "browser_console_messages" not in self._tools:
            return False
        from app.browser.observer import newer

        before = await self._barrier_events()
        await self._call("browser_press_key", {"key": ARM_KEY})
        after = await self._barrier_events()
        return bool(newer(before, after)) and after[-1]["armed"] is True

    async def release_barrier(self) -> None:
        """Press Pause: an approved submit may send, or the user has control. A page that was never
        armed ignores it. Never held back by a pause: it is what lets the user act."""
        if "browser_press_key" in self._tools:
            async with self.no_pause():
                await self._call("browser_press_key", {"key": RELEASE_KEY})

    async def bring_to_front(self) -> bool:
        """Show the agent's browser window over other windows (Playwright's bringToFront on the
        current tab). False when the server can't, which changes nothing else."""
        if "browser_tabs" not in self._tools:
            return False
        listing = await self._call("browser_tabs", {"action": "list"})
        current = re.search(r"^\s*-\s*(\d+):\s*\(current\)", listing, re.M)
        await self._call("browser_tabs", {"action": "select", "index": int(current.group(1)) if current else 0})
        return True

    async def blocked_sends(self) -> list[dict[str, Any]]:
        from app.browser.observer import parse_console

        return parse_console(await self.console()).blocked

    async def settle(self, seconds: float = 1.0) -> None:
        """Give the page a moment after a click: some pages send from a transition or a timer."""
        if "browser_wait_for" in self._tools:
            await self._call("browser_wait_for", {"time": seconds})
        else:
            await asyncio.sleep(seconds)

    async def press_next(self, ref: str, label: str) -> None:
        """Press a Next control the user approved, with the send barrier armed first."""
        if not await self.arm_barrier():
            raise ApprovalRequired("The browser helper didn't confirm the send barrier; not pressing Next",
                                   detail={"ref": ref})
        await self.click(ref, label)

    async def submit(self, ref: str, label: str, approval: Approval) -> None:
        """Click a submit control, at most once per approval, on the page the user approved.

        Order matters: re-read the page, compare it with the approved digest,
        write the durable ledger entry, then click. A crash after the click
        leaves the entry behind, so a restart can never click again.
        """
        if self.ledger.attempted(approval.task_id, approval.nonce):
            raise SubmitAlreadyAttempted("Approval was already used", detail={"task_id": approval.task_id})
        if approval.target_ref != ref:
            raise ApprovalRequired("Approval is for a different button", detail={"ref": ref})
        snap = await self.snapshot()
        if approval.page_url and snap.url and approval.page_url != snap.url:
            raise PageChangedSinceReview("The page address changed since review", detail={"url": snap.url})
        if snap.by_ref(ref) is None:
            raise PageChangedSinceReview("The submit button is gone", detail={"ref": ref})
        if review_digest(snap, ref, attached_files(await self.console())) != approval.digest:
            raise PageChangedSinceReview("The job, a field or the submit button changed since review")
        self._check_frame(ref, snap)
        async with self.no_pause():  # once the ledger says "clicked", the click must follow
            self.ledger.begin(approval.task_id, approval.nonce, {"url": snap.url, "label": label})
            await self.release_barrier()  # armed by an earlier Next on this same page (one-page multi-step forms)
            await self._call("browser_click", {self._click_target_key: ref, "element": label})

    def _node(self, ref: str) -> AriaNode:
        snap = self._last_snapshot
        node = snap.by_ref(ref) if snap else None
        if node is None:
            raise PolicyViolation("Element ref is not in the latest snapshot", detail={"ref": ref})
        return node

    def _check_frame(self, ref: str, snap: PageSnapshot | None = None) -> None:
        """An element inside an iframe may only be touched if the frame's host is approved.

        Playwright MCP gives each iframe a ``/baseURI`` and prefixes the refs of
        its elements (``f1e5``). A frame we can't place is refused. The base URI
        is what the framed document reports, which a hostile frame could set
        with ``<base href>``; see docs/KNOWN_ISSUES.md.
        """
        snap = snap or self._last_snapshot
        if snap is None:
            raise PolicyViolation("Take a snapshot before acting", detail={"ref": ref})
        in_frame, frame_url = snap.frame_url_of(ref)
        if not in_frame:
            return
        if not frame_url:
            raise PolicyViolation("Element is inside a frame whose address is unknown", detail={"ref": ref})
        policy.check_url(frame_url, self._config.allowed_hosts)

    def _refuse_submit_like(self, ref: str) -> None:
        """For fills: a fill target that is itself a submit-like button or link."""
        node = self._node(ref)
        if node.role in {"button", "link"} and policy.looks_like_submit(node.name):
            raise ApprovalRequired("This control looks like a submit; use submit() with an approval",
                                   detail={"ref": ref, "label": node.name})

    def _refuse_submit_click(self, ref: str) -> None:
        """For clicks: any element whose text reads like a submit, whatever its role.

        Sites build submit controls from styled divs and spans, so the role
        says nothing. Form controls (a textbox, a combobox, an option) are
        exempt: clicking them focuses or opens them and sends nothing.
        """
        node = self._node(ref)
        if node.role in FIELD_ROLES or node.role == "option":
            return
        if policy.looks_like_submit(_own_text(node)):
            raise ApprovalRequired("This control looks like a submit; use submit() with an approval",
                                   detail={"ref": ref, "label": _own_text(node)[:80]})


def _own_text(node: AriaNode, limit: int = 160) -> str:
    """Name, value and text of a node and its non-interactive descendants, bounded."""
    parts: list[str] = []

    def visit(n: AriaNode, top: bool) -> None:
        if not top and n.ref and (n.role in FIELD_ROLES or n.role in {"button", "link"}):
            return  # a nested control has its own text and its own check
        parts.extend(x for x in (n.name, n.value, *n.texts) if x)
        for c in n.children:
            visit(c, False)

    visit(node, True)
    return " ".join(parts)[:limit]
