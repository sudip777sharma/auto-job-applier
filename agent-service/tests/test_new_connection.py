"""After a fault the app starts clean with its browser. The browser's profile can be open only once, so a connection that
is no use any more has to be closed before the next one is opened."""

import asyncio
import contextlib
import os
import subprocess
import sys
import time

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.api import runtime as rt_module
from app.api.runtime import Runtime
from app.config import get_settings
from tests.conftest import PG_DSN
from tests.fakes import FakeMcp, FakePage


def _runtime(pg, connect, settings):
    schema = pg.execute("SELECT current_schema() AS s").fetchone()["s"]
    return Runtime(settings, dsn=f"{PG_DSN}?options=-csearch_path%3D{schema},public", mcp_connect=connect, llm=None, embedder=None,
                   vision=None, checkpointer=InMemorySaver())


async def test_a_connection_that_answers_is_kept_and_a_dead_one_is_closed_first(pg, monkeypatch):
    monkeypatch.setattr(rt_module, "ANSWERS_WITHIN_SECONDS", 0.2)
    log, clients = [], []

    @contextlib.asynccontextmanager
    async def connect():
        clients.append(FakeMcp(FakePage(url="http://127.0.0.1/", title="", elements=[])))
        log.append("open")
        yield clients[-1]
        log.append("closed")

    rt = _runtime(pg, connect, get_settings())
    try:
        first = await rt.browser()
        await rt.renew_browser()
        assert await rt.browser() is not first and log == ["open"], "it answers: the same browser, nothing kept from the form that failed"

        async def hangs(name, arguments):
            await asyncio.sleep(60)

        clients[0].call = hangs
        await rt.renew_browser()
        assert log == ["open", "closed", "open"] and await rt.browser() is rt.gateway

        clients[1].call = hangs  # and when the old window is slow to go, the next connection fails too: tried again
        real, FakeMcp.call = FakeMcp.call, hangs
        try:
            asyncio.get_running_loop().call_later(2.5, lambda: setattr(FakeMcp, "call", real))
            await rt.renew_browser()
        finally:
            FakeMcp.call = real
        assert log[3:].count("open") == log[3:].count("closed") >= 2, "never two at once"
        assert await rt.browser() is rt.gateway and len(clients) == log.count("open")
    finally:
        await rt.close()
    assert log[-1] == "closed"


@pytest.mark.integration
async def test_the_real_browser_with_its_saved_profile_opens_again(pg, tmp_path):
    from app.browser.mcp_client import connect
    from app.launcher import mcp_command

    s = get_settings().model_copy(update={"mcp_port": 8958, "browser_profile_dir": tmp_path / "profile", "screenshot_dir": tmp_path / "shots"})
    for folder in (s.browser_profile_dir, s.screenshot_dir):
        folder.mkdir(parents=True)
    npx = os.environ.get("AJA_TEST_NPX", "npx.cmd" if sys.platform == "win32" else "npx")
    proc = subprocess.Popen(mcp_command(s, npx) + os.environ.get("AJA_TEST_MCP_ARGS", "").split(), cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rt = _runtime(pg, lambda: connect(f"http://127.0.0.1:{s.mcp_port}/mcp"), s)
    try:
        for _ in range(40):
            try:
                await rt.browser()
                break
            except Exception:  # still starting
                await rt.desk.leave()
                time.sleep(1)
        assert "Page" in await rt.desk._client.call("browser_navigate", {"url": "data:text/html,<title>One</title>"})

        async def broken(name, arguments):
            raise RuntimeError("Server-sent event exceeded the 1048576 byte limit")

        rt.desk._client.call = broken
        await rt.renew_browser()
        await rt.browser()
        assert "Two" in await rt.desk._client.call("browser_navigate", {"url": "data:text/html,<title>Two</title>"})
    finally:
        await rt.close()
        proc.terminate()
        proc.wait(10)
