"""The only path from the agent to the browser.

``BrowserGateway`` wraps a Playwright MCP connection and enforces policy on
every call: tool allowlist, host allowlist, safe upload paths, and a
single-use approval for anything that submits. It also records per-call
latency so benchmarks come from real runs, not guesses.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from app.browser import policy
from app.browser.snapshot import PageSnapshot, parse_tool_response
from app.core.errors import ApprovalRequired, PolicyViolation, ToolCallFailed, ToolUnavailable


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    input_schema: dict[str, Any]


class McpToolClient(Protocol):
    async def list_tools(self) -> list[ToolSpec]: ...

    async def call(self, name: str, arguments: dict[str, Any]) -> str: ...


@dataclass(frozen=True, slots=True)
class Approval:
    """Issued by the workflow only after the user approves one submission."""

    task_id: str
    page_url: str | None
    target_ref: str
    nonce: str = field(default_factory=lambda: uuid.uuid4().hex)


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


class BrowserGateway:
    def __init__(self, client: McpToolClient, config: GatewayConfig) -> None:
        self._client = client
        self._config = config
        self._tools: dict[str, ToolSpec] = {}
        self._fill_target_key = "target"
        self._click_target_key = "target"
        self._last_snapshot: PageSnapshot | None = None
        self._used_nonces: set[str] = set()
        self.metrics: list[CallMetric] = []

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
    def allowed_hosts(self) -> frozenset[str]:
        return self._config.allowed_hosts

    @property
    def last_snapshot(self) -> PageSnapshot | None:
        return self._last_snapshot

    # ------------------------------------------------------------------ calls

    async def _call(self, name: str, arguments: dict[str, Any]) -> str:
        policy.check_tool(name)
        if name not in self._tools:
            raise ToolUnavailable(f"Tool {name} was not offered by the MCP server")
        started = time.perf_counter()
        ok = False
        try:
            text = await asyncio.wait_for(self._client.call(name, arguments), timeout=self._config.timeout_seconds)
            if text.lstrip().startswith("### Error") or "\n### Error\n" in text:
                raise ToolCallFailed(f"{name} reported an error", detail={"response": text[:500]})
            ok = True
            return text
        except asyncio.TimeoutError as exc:
            raise ToolCallFailed(f"{name} timed out", detail={"timeout": self._config.timeout_seconds}) from exc
        finally:
            self.metrics.append(CallMetric(name, time.perf_counter() - started, ok))

    async def navigate(self, url: str) -> None:
        policy.check_url(url, self._config.allowed_hosts)
        await self._call("browser_navigate", {"url": url})
        self._last_snapshot = None

    async def snapshot(self) -> PageSnapshot:
        text = await self._call("browser_snapshot", {})
        snap = parse_tool_response(text)
        if snap.url:
            # The page may have redirected somewhere we never approved.
            policy.check_url(snap.url, self._config.allowed_hosts)
        self._last_snapshot = snap
        return snap

    async def console(self) -> str:
        """All console lines since the session began; the harness reads its own lines from here."""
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
            payload.append(item)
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
        await self.click(ref, label)
        await self._call("browser_file_upload", {"paths": [str(safe)]})
        return safe

    async def click(self, ref: str, label: str) -> None:
        self._refuse_submit_like(ref)
        await self._call("browser_click", {self._click_target_key: ref, "element": label})

    async def submit(self, ref: str, label: str, approval: Approval) -> None:
        """Click a submit control. Requires a fresh, unused, matching approval."""
        if approval.nonce in self._used_nonces:
            raise ApprovalRequired("Approval was already used")
        snap = self._last_snapshot
        if snap is None:
            raise ApprovalRequired("Take a snapshot before submitting")
        if approval.target_ref != ref or (approval.page_url and snap.url and approval.page_url != snap.url):
            raise ApprovalRequired("Approval does not match this page or button", detail={"ref": ref})
        self._used_nonces.add(approval.nonce)
        await self._call("browser_click", {self._click_target_key: ref, "element": label})

    def _refuse_submit_like(self, ref: str) -> None:
        snap = self._last_snapshot
        node = snap.by_ref(ref) if snap else None
        if node is None:
            raise PolicyViolation("Element ref is not in the latest snapshot", detail={"ref": ref})
        if node.role in {"button", "link"} and policy.looks_like_submit(node.name):
            raise ApprovalRequired("This control looks like a submit; use submit() with an approval",
                                   detail={"ref": ref, "label": node.name})
