"""Thin adapter from a FastMCP client to the gateway's ``McpToolClient``.

The harness calls MCP directly rather than through LangChain tool wrappers:
it needs raw text responses and schemas, and no model sits in this path.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from app.browser.gateway import ToolSpec
from app.core.errors import ToolCallFailed


# One answer can hold a long page or its whole log. The library stops at 1 MB and then ends the call, and with it the
# form being filled. The browser tool runs on this computer, so there is nothing to protect against here.
MAX_ANSWER_BYTES = 64 * 1024 * 1024


class FastMcpToolClient:
    def __init__(self, client: Client) -> None:
        self._client = client

    async def list_tools(self) -> list[ToolSpec]:
        tools = await self._client.list_tools()
        return [ToolSpec(name=t.name, input_schema=dict(t.input_schema or {})) for t in tools]

    async def call(self, name: str, arguments: dict[str, Any]) -> str:
        result = await self._client.call_tool(name, arguments, raise_on_error=False)
        text = "\n".join(getattr(block, "text", "") for block in result.content if getattr(block, "type", "") == "text")
        if result.is_error:
            message = " ".join(text.split())[:300] or "no message from the server"
            raise ToolCallFailed(f"{name} failed: {message}", detail={"response": text[:2000]})
        return text


@asynccontextmanager
async def connect(url: str, timeout_seconds: float = 30.0) -> AsyncIterator[FastMcpToolClient]:
    if not url.startswith(("http://", "https://")):
        # fastmcp treats non-URL strings as local scripts to execute.
        raise ValueError("MCP target must be an http(s) URL")
    async with Client(StreamableHttpTransport(url, max_sse_event_size=MAX_ANSWER_BYTES), timeout=timeout_seconds) as client:
        yield FastMcpToolClient(client)
