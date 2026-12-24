"""Process-wide resources for the API: database pool, browser, models, tasks.

One browser, one task at a time: the agent browser is a single shared window,
so application and discovery runs are serialized by a lock.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.browser.domains import approved_hosts
from app.browser.gateway import BrowserGateway, GatewayConfig, McpToolClient
from app.browser.own_chrome import OwnChrome
from app.config import Settings
from app.core.errors import AgentError
from app.llm.client import LlmClient
from app.profile.models import CandidateProfile
from app.rag.embed import Embedder
from app.storage import repository as repo
from app.vision.observer import VisionService
from app.workflow.application_graph import Services, build_application_graph

log = logging.getLogger(__name__)

ANSWERS_WITHIN_SECONDS = 15.0  # a browser that takes longer to list its tabs, or to close, is taken for gone
OPEN_AGAIN_TRIES = 5


@dataclass
class TaskInfo:
    task_id: str
    kind: str
    status: str = "queued"
    interrupt: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    updated: float = field(default_factory=time.time)


class Runtime:
    def __init__(self, settings: Settings, *, dsn: str, mcp_connect: Callable[[], Any],
                 llm: LlmClient | None, embedder: Embedder | None, vision: VisionService | None,
                 checkpointer: BaseCheckpointSaver) -> None:
        self.settings = settings
        self.pool = ConnectionPool(dsn, kwargs={"row_factory": dict_row}, min_size=1, max_size=6, open=True)
        self._mcp_connect = mcp_connect
        self._stack = contextlib.AsyncExitStack()
        self._client: McpToolClient | None = None
        self.gateway: BrowserGateway | None = None
        self.llm = llm
        self.embedder = embedder
        self.vision = vision
        self.checkpointer = checkpointer
        self.own = OwnChrome(settings.state_dir, settings.chrome_extension_dir, port=settings.api_port)
        self.own.install()
        self.tasks: dict[str, TaskInfo] = {}
        self.browser_lock = asyncio.Lock()
        with self.pool.connection() as conn:
            repo.migrate(conn)

    async def browser(self) -> BrowserGateway:
        if self.gateway is None:
            if self._client is None:
                self._client = await self._stack.enter_async_context(self._mcp_connect())
            s = self.settings
            gw = BrowserGateway(self._client, GatewayConfig(s.allowed_hosts, s.upload_root, s.upload_extensions,
                                                             s.upload_max_bytes, s.tool_timeout_seconds))
            await gw.connect()
            self.gateway = gw
        with self.pool.connection() as conn:
            self.gateway.set_allowed_hosts(approved_hosts(conn) | self.settings.allowed_hosts)
        return self.gateway

    async def renew_browser(self) -> None:
        """After a fault: start clean. The connection is kept if the browser still answers on it. If not, it is closed
        first, because the profile can be open only once, and the browser is opened again."""
        self.gateway = None
        if self._client is None or await self._answers():
            return
        log.warning("the agent's browser doesn't answer; opening it again")
        for _ in range(OPEN_AGAIN_TRIES):  # the old window may need a moment to close
            await self._leave_browser()
            await asyncio.sleep(1)
            with contextlib.suppress(Exception):
                await self.browser()
                if await self._answers():
                    return

    async def _answers(self) -> bool:
        try:
            await asyncio.wait_for(self._client.call("browser_tabs", {"action": "list"}), ANSWERS_WITHIN_SECONDS)  # type: ignore[union-attr]
            return True
        except Exception:  # whatever it is, this connection is no use any more
            return False

    async def _leave_browser(self) -> None:
        stack, self._stack, self._client, self.gateway = self._stack, contextlib.AsyncExitStack(), None, None
        try:
            await asyncio.wait_for(stack.aclose(), ANSWERS_WITHIN_SECONDS)
        except Exception:
            log.warning("the connection to the agent's browser didn't close cleanly")

    async def close(self) -> None:
        await self._leave_browser()
        self.pool.close()

    # ------------------------------------------------------------------ tasks

    def spawn(self, kind: str, work: Callable[[TaskInfo], Awaitable[None]], task_id: str | None = None) -> TaskInfo:
        info = self.tasks.get(task_id or "") or TaskInfo(task_id or uuid.uuid4().hex, kind)
        self.tasks[info.task_id] = info
        info.status, info.error, info.interrupt = "running", None, None

        async def run() -> None:
            try:
                async with self.browser_lock:
                    await work(info)
            except AgentError as exc:
                info.status, info.error = "error", f"{exc.code}: {exc}"
            except Exception as exc:  # surfaced to the UI; full trace in the log
                log.exception("task %s failed", info.task_id)
                info.status, info.error = "error", f"{type(exc).__name__}: {exc}"
            info.updated = time.time()

        asyncio.get_running_loop().create_task(run())
        return info

    async def drive_application(self, info: TaskInfo, payload: dict | Command, profile: CandidateProfile) -> None:
        gateway = await self.browser()
        with self.pool.connection() as conn:
            graph = build_application_graph(gateway, profile, self.checkpointer,
                                            Services(llm=self.llm, conn=conn, embedder=self.embedder,
                                                     vision=self.vision, screenshot_dir=self.settings.screenshot_dir,
                                                     guess_fields=self.settings.guess_fields, own=self.own))
            cfg = {"configurable": {"thread_id": info.task_id}, "recursion_limit": 80}
            result = await graph.ainvoke(payload, cfg)
        if "__interrupt__" in result:
            info.status, info.interrupt = "waiting_user", result["__interrupt__"][0].value
        else:
            info.status, info.interrupt = result.get("status", "done"), None
        info.result = {k: result.get(k) for k in ("status", "filled", "questions", "events", "uploaded_file")}

    async def application_state(self, task_id: str, profile: CandidateProfile) -> dict[str, Any] | None:
        graph = build_application_graph(self.gateway, profile, self.checkpointer)  # type: ignore[arg-type]
        snap = await graph.aget_state({"configurable": {"thread_id": task_id}})
        if not snap or not snap.values:
            return None
        pending = [i.value for t in snap.tasks for i in t.interrupts]
        return {"values": snap.values, "interrupt": pending[0] if pending else None}
