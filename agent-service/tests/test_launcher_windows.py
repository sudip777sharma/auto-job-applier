"""Section 4: launcher fixes found on Windows. Run on Linux with Windows' choices simulated;
nothing here starts a real browser, npm or Ollama."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from uvicorn.config import Config

import app.launcher as launcher
from app.config import Settings


def settings(tmp_path: Path) -> Settings:
    return Settings(upload_root=tmp_path / "docs", screenshot_dir=tmp_path / "shots", log_dir=tmp_path / "logs",
                    browser_profile_dir=tmp_path / "profile", ui_dist=tmp_path / "ui" / "dist")


def test_the_app_runs_on_a_selector_loop_even_on_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")  # uvicorn's "auto" would pick ProactorEventLoop here
    factory = Config(app=lambda *a: None, loop=launcher.EVENT_LOOP).get_loop_factory()
    assert factory is asyncio.SelectorEventLoop


def test_mcp_listens_on_ipv4_and_never_waits_for_a_prompt(tmp_path):
    cmd = launcher.mcp_command(settings(tmp_path), "npx")
    assert cmd[cmd.index("--host") + 1] == "127.0.0.1" and "--yes" in cmd
    assert "--allow-unrestricted-file-access" not in cmd


class FakeProc:
    def __init__(self, code=None):
        self.returncode = code
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True


def test_mcp_output_goes_to_a_log_file_not_nowhere(tmp_path, monkeypatch):
    s = settings(tmp_path)
    seen = {}

    def fake_popen(cmd, cwd, stdin, stdout, stderr):
        seen.update(cmd=cmd, cwd=cwd, out=stdout.name, err=stderr)
        return FakeProc()

    monkeypatch.setattr(launcher.shutil, "which", lambda name: "/usr/bin/npx")
    monkeypatch.setattr(launcher.subprocess, "Popen", fake_popen)
    launcher.start_mcp(s)
    assert seen["out"] == str(s.mcp_log) and seen["err"] == subprocess.STDOUT and seen["cwd"] == s.upload_root
    assert "@playwright/mcp@0.0.88" in s.mcp_log.read_text()


def test_mcp_that_exits_early_is_started_once_more(tmp_path, monkeypatch):
    s = settings(tmp_path)
    procs = [FakeProc(code=1), FakeProc()]
    started = []
    monkeypatch.setattr(launcher, "start_mcp", lambda _s: started.append(1) or procs[len(started) - 1])
    answers = iter([False, True])
    monkeypatch.setattr(launcher, "_check_mcp", lambda url: _done({"ok": next(answers, True)}))
    monkeypatch.setattr(launcher.time, "sleep", lambda _x: None)
    assert launcher.wait_for_mcp(s, first_wait=5) is procs[1] and len(started) == 2


def test_mcp_that_never_answers_is_stopped_and_reported(tmp_path, monkeypatch, caplog):
    s = settings(tmp_path)
    procs = [FakeProc(), FakeProc()]
    monkeypatch.setattr(launcher, "start_mcp", lambda _s: procs.pop(0))
    monkeypatch.setattr(launcher, "_check_mcp", lambda url: _done({"ok": False}))
    monkeypatch.setattr(launcher.time, "sleep", lambda _x: None)
    clock = iter(range(0, 10_000, 50))
    monkeypatch.setattr(launcher.time, "time", lambda: next(clock))
    assert launcher.wait_for_mcp(s, first_wait=100) is None
    assert "did not answer in time" in caplog.text and str(s.mcp_log) in caplog.text


async def _resolved(value):
    return value


def _done(value):
    return _resolved(value)


def test_npm_is_retried_before_giving_up(tmp_path, monkeypatch):
    codes = iter([1, 1, 0])
    calls = []
    monkeypatch.setattr(launcher.subprocess, "run",
                        lambda cmd, cwd: calls.append(cmd) or subprocess.CompletedProcess(cmd, next(codes)))
    monkeypatch.setattr(launcher.time, "sleep", lambda _x: None)
    assert launcher.run_with_retries(["npm", "ci"], tmp_path) and len(calls) == 3
    codes = iter([1, 1, 1])
    assert not launcher.run_with_retries(["npm", "ci"], tmp_path)


def test_ui_is_rebuilt_when_its_sources_changed(tmp_path):
    s = settings(tmp_path)
    src = s.ui_dist.parent / "src"
    src.mkdir(parents=True)
    (src / "home.tsx").write_text("x")
    assert launcher.ui_is_stale(s)                       # never built
    s.ui_dist.mkdir(parents=True)
    (s.ui_dist / "index.html").write_text("built")
    old = time.time() - 100
    os.utime(src / "home.tsx", (old, old))
    assert not launcher.ui_is_stale(s)
    (src / "home.tsx").write_text("changed")             # e.g. a git pull brought the new home page
    assert launcher.ui_is_stale(s)


def test_the_log_leaves_out_the_panel_s_questions():
    import logging
    from logging.config import dictConfig

    from uvicorn.config import LOGGING_CONFIG

    launcher.quieter_log()
    dictConfig(LOGGING_CONFIG)  # uvicorn sets up its log after us
    access, seen = logging.getLogger("uvicorn.access"), []
    handler = logging.Handler()
    handler.emit = lambda r: seen.append((r.args[1], r.args[2], r.args[4]))
    access.addHandler(handler)
    line = '%s - "%s %s HTTP/%s" %d'
    for method, path, status in (("GET", "/api/auto/state?island=1", 200), ("GET", "/api/applications/ab/events", 200), ("GET", "/api/auto/state", 401), ("POST", "/api/auto/reply", 200), ("GET", "/", 200)):
        access.info(line, "127.0.0.1:1", method, path, "1.1", status)
    access.removeHandler(handler)
    access.filters.clear()
    assert seen == [("GET", "/api/auto/state", 401), ("POST", "/api/auto/reply", 200), ("GET", "/", 200)]
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.NOTSET)


def test_the_screens_that_came_with_the_version_need_no_build(tmp_path, monkeypatch):
    s = settings(tmp_path)
    ui = s.ui_dist.parent
    (ui / "src").mkdir(parents=True)
    (ui / "src" / "home.tsx").write_text("x")
    (ui / "built" / "assets").mkdir(parents=True)
    (ui / "built" / "index.html").write_text("built and tested")
    old = time.time() - 100
    os.utime(ui / "built" / "index.html", (old, old))  # a download gives every file any time it likes
    monkeypatch.setattr(launcher, "run_with_retries", lambda *a, **k: pytest.fail("nothing is built here"))
    assert launcher.build_ui(s) and (s.ui_dist / "index.html").read_text() == "built and tested" and (s.ui_dist / "assets").is_dir()


def test_missing_embedding_model_is_reported_with_the_command_when_no_one_can_answer(tmp_path, monkeypatch, capsys):
    s = settings(tmp_path)
    monkeypatch.setattr(sys, "stdin", None)
    health = {"ollama": {"ok": True, "embedding_model": False}}
    assert not launcher.offer_embedding_model(s, health)
    assert f"ollama pull {s.embedding_model}" in capsys.readouterr().out


def test_missing_embedding_model_is_downloaded_only_on_yes(tmp_path, monkeypatch, capsys):
    s = settings(tmp_path)

    class Tty:
        def isatty(self):
            return True

    monkeypatch.setattr(sys, "stdin", Tty())
    pulled = []

    class Stream:
        def __init__(self, method, url, json, timeout):
            pulled.append(json["model"])

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def raise_for_status(self):
            pass

        def iter_lines(self):
            return iter(['{"status":"success"}'])

    monkeypatch.setattr(launcher.httpx, "stream", Stream)
    health = {"ollama": {"ok": True, "embedding_model": False}}
    assert not launcher.offer_embedding_model(s, health, ask=lambda _q: "n") and pulled == []
    assert launcher.offer_embedding_model(s, health, ask=lambda _q: "y") and pulled == [s.embedding_model]
    assert not launcher.offer_embedding_model(s, {"ollama": {"ok": True, "embedding_model": True}}, ask=pytest.fail)
