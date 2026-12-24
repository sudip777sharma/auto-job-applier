"""Process-wide resources for the API: database pool, browsers, models, tasks.

The agent works at one or two desks. Each has a browser window of its own, and one run at a time works there, so what
happens in a window is always one thing after another. With two, the next form is filled while the user looks at this one.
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
    desk: "Desk | None" = None  # the browser its page is open in
    status: str = "queued"
    interrupt: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    updated: float = field(default_factory=time.time)


class Desk:
    """One of the agent's browsers, with the connection to it. One run at a time works at a desk."""

    def __init__(self, runtime: Runtime, connect: Callable[[], Any]) -> None:
        self._rt, self._connect = runtime, connect
        self._stack = contextlib.AsyncExitStack()
        self._client: McpToolClient | None = None
        self.gateway: BrowserGateway | None = None
        self.lock = asyncio.Lock()

    async def browser(self) -> BrowserGateway:
        if self.gateway is None:
            if self._client is None:
                self._client = await self._stack.enter_async_context(self._connect())
            s = self._rt.settings
            gw = BrowserGateway(self._client, GatewayConfig(s.allowed_hosts, s.upload_root, s.upload_extensions,
                                                             s.upload_max_bytes, s.tool_timeout_seconds))
            await gw.connect()
            self.gateway = gw
        with self._rt.pool.connection() as conn:
            self.gateway.set_allowed_hosts(approved_hosts(conn) | self._rt.settings.allowed_hosts)
        return self.gateway

    async def renew(self) -> None:
        """After a fault: start clean. The connection is kept if the browser still answers on it. If not, it is closed
        first, because the profile can be open only once, and the browser is opened again."""
        self.gateway = None
        if self._client is None or await self.answers():
            return
        log.warning("the agent's browser doesn't answer; opening it again")
        for _ in range(OPEN_AGAIN_TRIES):  # the old window may need a moment to close
            await self.leave()
            await asyncio.sleep(1)
            with contextlib.suppress(Exception):
                await self.browser()
                if await self.answers():
                    return

    async def answers(self) -> bool:
        """Does the browser answer? The first call also opens its window."""
        try:
            await asyncio.wait_for(self._client.call("browser_tabs", {"action": "list"}), ANSWERS_WITHIN_SECONDS)  # type: ignore[union-attr]
            return True
        except Exception:  # whatever it is, this connection is no use any more
            return False

    async def leave(self) -> None:
        stack, self._stack, self._client, self.gateway = self._stack, contextlib.AsyncExitStack(), None, None
        try:
            await asyncio.wait_for(stack.aclose(), ANSWERS_WITHIN_SECONDS)
        except Exception:
            log.warning("the connection to the agent's browser didn't close cleanly")


class Runtime:
    def __init__(self, settings: Settings, *, dsn: str, mcp_connect: Callable[[], Any],
                 llm: LlmClient | None, embedder: Embedder | None, vision: VisionService | None,
                 checkpointer: BaseCheckpointSaver, second_connect: Callable[[], Any] | None = None) -> None:
        self.settings = settings
        self.pool = ConnectionPool(dsn, kwargs={"row_factory": dict_row}, min_size=1, max_size=8, open=True)
        # The second one, when there is one, fills the next form while the user looks at the current one.
        self.desks = [Desk(self, mcp_connect), *([Desk(self, second_connect)] if second_connect else [])]
        self.desk = self.desks[0]  # where the form is that the user sees
        self.llm = llm
        self.embedder = embedder
        self.vision = vision
        self.checkpointer = checkpointer
        self.own = OwnChrome(settings.state_dir, settings.chrome_extension_dir, port=settings.api_port)
        self.own.install()
        self.tasks: dict[str, TaskInfo] = {}
        with self.pool.connection() as conn:
            repo.migrate(conn)

    @property
    def gateway(self) -> BrowserGateway | None:
        """The current desk's browser; None until it was first used."""
        return self.desk.gateway

    def other_desk(self) -> Desk | None:
        return next((d for d in self.desks if d is not self.desk), None)

    async def browser(self) -> BrowserGateway:
        return await self.desk.browser()

    async def renew_browser(self) -> None:
        await self.desk.renew()

    async def close(self) -> None:
        for desk in self.desks:
            await desk.leave()
        self.pool.close()

    # ------------------------------------------------------------------ tasks

    def spawn(self, kind: str, work: Callable[[TaskInfo], Awaitable[None]], task_id: str | None = None, *, desk: Desk | None = None) -> TaskInfo:
        """Run ``work`` at a desk: the given one, the one where this task's page is open, or the current one."""
        info = self.tasks.get(task_id or "") or TaskInfo(task_id or uuid.uuid4().hex, kind)
        self.tasks[info.task_id] = info
        info.desk = at = desk or info.desk or self.desk
        info.status, info.error, info.interrupt = "running", None, None

        async def run() -> None:
            try:
                async with at.lock:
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
        gateway = await (info.desk or self.desk).browser()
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
