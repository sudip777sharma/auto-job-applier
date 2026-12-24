"""One command to run the whole product on the laptop.

    python -m app.launcher              # checks, starts MCP if needed, API + UI, opens the browser
    python -m app.launcher --check      # health check only; exit code 1 if something required is down

Required: PostgreSQL, Ollama with qwen3:4b, Playwright MCP (started here if
not running). Optional: the embedding model (keyword search without it),
Mirage (no visual evidence without it), the built UI (API only without it).
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings, get_settings

PLAYWRIGHT_MCP_VERSION = "0.0.88"
# psycopg's async driver refuses Windows' default ProactorEventLoop, so the app crashed at
# startup there. A selector loop works on every platform; the app starts no asyncio subprocesses.
EVENT_LOOP = "asyncio:SelectorEventLoop"

log = logging.getLogger("aja.launcher")


async def _check_mcp(url: str) -> dict[str, Any]:
    from app.browser.mcp_client import connect

    try:
        async with connect(url, 5) as client:
            names = {t.name for t in await client.list_tools()}
        return {"ok": "browser_fill_form" in names, "tools": len(names),
                "console": "browser_console_messages" in names}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}


def _check_mirage() -> dict[str, Any]:
    from app.vision.mirage import disable_telemetry

    disable_telemetry()  # before cactus is imported, here or anywhere else
    spec = importlib.util.find_spec("cactus")
    if spec is None:
        return {"ok": False, "error": "not installed (optional): pip install -r requirements-vision.txt"}
    try:
        import cactus  # noqa: PLC0415

        has = hasattr(cactus, "Mirage")
        return {"ok": has, "module": getattr(cactus, "__file__", "?"),
                "error": None if has else "`cactus` has no Mirage (wrong package?)"}
    except Exception as exc:
        return {"ok": False, "error": f"import failed: {exc}"[:200]}


async def check_services(s: Settings, runtime: Any = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    # PostgreSQL
    try:
        import psycopg

        from app.storage.repository import has_pgvector

        with psycopg.connect(s.database_url, connect_timeout=3, row_factory=psycopg.rows.dict_row) as c:
            out["postgres"] = {"ok": True, "pgvector": has_pgvector(c)}
    except Exception as exc:
        out["postgres"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
    # Ollama
    try:
        tags = httpx.get(f"{s.ollama_base_url}/api/tags", timeout=3).json()
        names = [m["name"] for m in tags.get("models", [])]
        out["ollama"] = {"ok": any(n.startswith(s.ollama_model) for n in names), "models": names,
                         "embedding_model": any(n.startswith(s.embedding_model) for n in names)}
        if not out["ollama"]["ok"]:
            out["ollama"]["error"] = f"{s.ollama_model} not pulled"
    except Exception as exc:
        out["ollama"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
    out["mcp"] = await _check_mcp(s.mcp_url)
    out["mirage"] = _check_mirage()
    out["harness"] = {"ok": s.harness_script.exists(), "path": str(s.harness_script)}
    out["ui"] = {"ok": (s.ui_dist / "index.html").exists()}
    out["ready"] = all(out[k]["ok"] for k in ("postgres", "ollama", "mcp"))
    return out


PRACTICE_DIR = Path(__file__).resolve().parent.parent / "test-pages" / "practice"


def start_practice_site(s: Settings) -> ThreadingHTTPServer | None:
    """Serve the made-up practice job on 127.0.0.1 so the whole flow can run without a real site."""
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

    handler = partial(Quiet, directory=str(PRACTICE_DIR))
    try:
        server = ThreadingHTTPServer(("127.0.0.1", s.practice_port), handler)
    except OSError as exc:
        log.warning("practice job not served on port %s: %s", s.practice_port, exc)
        return None
    threading.Thread(target=server.serve_forever, name="practice-site", daemon=True).start()
    log.info("practice job at %s", s.practice_url)
    return server


def ui_is_stale(s: Settings) -> bool:
    """True when the UI was never built or a source file changed after the last build."""
    index = s.ui_dist / "index.html"
    if not index.exists():
        return True
    ui_dir = s.ui_dist.parent
    sources = [*ui_dir.joinpath("src").rglob("*"), *(ui_dir / n for n in ("index.html", "package.json",
                                                                         "package-lock.json", "vite.config.ts"))]
    built = index.stat().st_mtime
    return any(f.is_file() and f.stat().st_mtime > built for f in sources)


def run_with_retries(cmd: list[str], cwd: Path, *, attempts: int = 3, wait_seconds: float = 5.0) -> bool:
    """npm ci and npx downloads fail now and then on a slow or flaky connection; try again before giving up."""
    for attempt in range(1, attempts + 1):
        if subprocess.run(cmd, cwd=cwd).returncode == 0:
            return True
        log.warning("%s failed (attempt %d of %d)", " ".join(cmd), attempt, attempts)
        if attempt < attempts:
            time.sleep(wait_seconds * attempt)
    return False


def build_ui(s: Settings) -> bool:
    """Take the screens that came with this version, or build them when their sources were changed here (needs Node.js/npm)."""
    ui_dir = s.ui_dist.parent
    if not s.ui_dist.exists() and (ui_dir / "built" / "index.html").exists():
        shutil.copytree(ui_dir / "built", s.ui_dist, copy_function=shutil.copyfile)  # new dates: they aren't out of date
    if not ui_is_stale(s):
        return True
    npm = shutil.which("npm")
    if npm is None or not (ui_dir / "package.json").exists():
        log.warning("UI not built and npm not found; the API still works at /docs")
        return (s.ui_dist / "index.html").exists()
    log.info("building the UI")
    install = [npm, "ci"] if (ui_dir / "package-lock.json").exists() else [npm, "install"]
    for cmd in ([install] if not (ui_dir / "node_modules").exists() else []) + [[npm, "run", "build"]]:
        if not run_with_retries(cmd, ui_dir):
            log.error("UI build failed: %s", " ".join(cmd))
            return (s.ui_dist / "index.html").exists()  # an older build still works
    return True


def mcp_command(s: Settings, npx: str) -> list[str]:
    # --host 127.0.0.1: without it MCP listens on "localhost", which Windows can resolve to
    # the IPv6 address ::1 while the app connects to 127.0.0.1.
    return [npx, "--yes", f"@playwright/mcp@{PLAYWRIGHT_MCP_VERSION}", "--host", "127.0.0.1",
            "--port", str(s.mcp_port), "--user-data-dir", str(s.browser_profile_dir),
            "--init-script", str(s.harness_script), "--output-dir", str(s.screenshot_dir),
            # Playwright MCP waits half a second after every action, which was half of the time a form took (25 boxes, 76
            # actions). It still waits for whatever the page loads after an action, and lists are waited for by name.
            "--timeout-settle", "150",
            # Playwright MCP hides the automation from sites unless this flag is already set (see the file).
            "--config", str(s.harness_script.with_name("mcp-config.json"))]


def start_mcp(s: Settings) -> subprocess.Popen | None:
    npx = shutil.which("npx")
    if npx is None:
        log.error("npx not found; install Node.js or start Playwright MCP yourself on port %s", s.mcp_port)
        return None
    for folder in (s.browser_profile_dir, s.upload_root, s.screenshot_dir, s.log_dir):
        folder.mkdir(parents=True, exist_ok=True)
    cmd = mcp_command(s, npx)
    log.info("starting Playwright MCP in %s (output in %s): %s", s.upload_root, s.mcp_log, " ".join(cmd))
    # Playwright MCP only uploads files under its working directory or its output
    # directory. Run it inside the document store, so resumes can be uploaded and
    # nothing else on the disk can (never --allow-unrestricted-file-access).
    with s.mcp_log.open("a", encoding="utf-8") as out:
        out.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(cmd)}\n")
        out.flush()
        return subprocess.Popen(cmd, cwd=s.upload_root, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)


def stop(proc: subprocess.Popen) -> None:
    """End a helper with everything it started. On Windows npx is a script that starts the service: ending the script
    alone left the service running, and the next version of the app went on with the old one's settings."""
    if proc.poll() is None and sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    elif proc.poll() is None:
        proc.terminate()


def start_second_browser(s: Settings) -> subprocess.Popen | None:
    """The service of the second browser, if it isn't there. Nobody waits for it: without it the forms are filled one after another."""
    if not s.second_browser:
        return None
    second = s.for_second_browser()
    return None if asyncio.run(_check_mcp(second.mcp_url))["ok"] else start_mcp(second)


def wait_for_mcp(s: Settings, *, first_wait: float = 180.0, retries: int = 1) -> subprocess.Popen | None:
    """Start MCP and wait for it. The first start downloads the package and its browser, which
    can take minutes; a start that exits early is tried again once."""
    proc = start_mcp(s)
    for attempt in range(retries + 1):
        if proc is None:
            return None
        deadline = time.time() + first_wait
        while time.time() < deadline:
            if asyncio.run(_check_mcp(s.mcp_url))["ok"]:
                return proc
            if proc.poll() is not None:
                break
            time.sleep(2)
        log.error("Playwright MCP %s; its output is in %s",
                  f"exited with code {proc.returncode}" if proc.poll() is not None else "did not answer in time",
                  s.mcp_log)
        if proc.poll() is None:
            proc.terminate()
        if attempt < retries:
            time.sleep(5)
            proc = start_mcp(s)
    return None


def island_command() -> list[str]:
    return [sys.executable, "-m", "app.island"]


def start_island(s: Settings, token: str, *, popen=subprocess.Popen, find_spec=importlib.util.find_spec,
                 env: dict[str, str] | None = None) -> subprocess.Popen | None:
    """Open the floating island in a process of its own. Without it, the panel stays in the browser page.

    The address holds this launch's key, so it goes through the environment, never the command line
    (other programs on the computer can read a command line).
    """
    if not s.island:
        return None
    if find_spec("webview") is None:
        log.warning("the floating island needs pywebview (in requirements.txt); the panel stays in the browser page")
        return None
    import os  # noqa: PLC0415

    s.log_dir.mkdir(parents=True, exist_ok=True)
    child_env = {**(os.environ if env is None else env),
                 "AJA_ISLAND_URL": f"http://{s.api_host}:{s.api_port}/?k={token}#island"}
    try:
        with (s.log_dir / "island.log").open("a", encoding="utf-8") as out:
            out.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(island_command())}\n")
            out.flush()
            return popen(island_command(), cwd=Path(__file__).resolve().parents[1], env=child_env,
                         stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
    except OSError as exc:
        log.warning("the floating island didn't start (%s); the panel stays in the browser page", exc)
        return None


def island_when_ready(s: Settings, token: str, started: list, *, timeout: float = 60.0) -> None:
    """Wait for the API to answer, then open the island (it loads the API's page at once)."""
    import socket  # noqa: PLC0415

    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((s.api_host, s.api_port), timeout=1):
                break
        except OSError:
            time.sleep(0.5)
    else:
        log.warning("the API didn't answer, so the floating island wasn't opened")
        return
    proc = start_island(s, token)
    if proc is not None:
        started.append(proc)


def offer_embedding_model(s: Settings, health: dict[str, Any], *, ask=input) -> bool:
    """Without the embedding model, search is by keywords only. Say so, and offer to download it."""
    ollama = health.get("ollama", {})
    if not ollama.get("ok") or ollama.get("embedding_model"):
        return False
    print(f"\n  The embedding model {s.embedding_model} isn't installed, so document search matches words, not meaning.")
    if not sys.stdin or not sys.stdin.isatty():
        print(f"  To add it, run: ollama pull {s.embedding_model}")
        return False
    if ask(f"  Download {s.embedding_model} now (about 50 MB)? [y/N] ").strip().lower() not in {"y", "yes"}:
        print(f"  Skipped. You can run later: ollama pull {s.embedding_model}")
        return False
    try:
        with httpx.stream("POST", f"{s.ollama_base_url}/api/pull", json={"model": s.embedding_model},
                          timeout=httpx.Timeout(30.0, read=600.0)) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if line and '"error"' in line:
                    print(f"  Download failed: {line[:200]}")
                    return False
    except httpx.HTTPError as exc:
        print(f"  Download failed: {exc}")
        return False
    print(f"  {s.embedding_model} is installed. Documents are indexed for meaning search when the app starts.")
    return True


async def make_runtime():
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    from app.api.runtime import Runtime
    from app.browser.mcp_client import connect
    from app.llm.client import OllamaLlm
    from app.rag.embed import OllamaEmbedder

    s = get_settings()
    health = await check_services(s)
    pool = AsyncConnectionPool(s.database_url, kwargs={"autocommit": True, "prepare_threshold": 0,
                                                       "row_factory": dict_row}, open=False)
    await pool.open()
    saver = AsyncPostgresSaver(pool)
    await saver.setup()
    vision = None
    if health["mirage"]["ok"]:
        from app.vision.mirage import analyze_screenshot
        from app.vision.observer import VisionService

        vision = VisionService(analyze_screenshot)
    s.screenshot_dir.mkdir(parents=True, exist_ok=True)
    s.upload_root.mkdir(parents=True, exist_ok=True)
    return Runtime(s, dsn=s.database_url, mcp_connect=lambda: connect(s.mcp_url, s.tool_timeout_seconds),
                   llm=OllamaLlm(s.ollama_base_url, s.ollama_model) if health["ollama"]["ok"] else None,
                   embedder=OllamaEmbedder(s.ollama_base_url, s.embedding_model)
                   if health["ollama"].get("embedding_model") else None,
                   vision=vision, checkpointer=saver,
                   second_connect=(lambda: connect(s.for_second_browser().mcp_url, s.tool_timeout_seconds)) if s.second_browser else None)


class NoPolls(logging.Filter):
    """The panel asks how things are every second. Those lines were nine of ten in the log and hid the rest."""

    def filter(self, record: logging.LogRecord) -> bool:
        said = record.getMessage()
        return not ('"GET /api/' in said and said.rstrip().endswith(("200", "200 OK")))


def quieter_log() -> None:
    logging.getLogger("uvicorn.access").addFilter(NoPolls())
    for name in ("httpx", "httpx2", "mcp.client.streamable_http"):  # a line or two for every browser call and every company read
        logging.getLogger(name).setLevel(logging.WARNING)


def _print(health: dict[str, Any]) -> None:
    for name in ("postgres", "ollama", "mcp", "mirage", "harness", "ui"):
        h = health[name]
        mark = "OK " if h["ok"] else ("-- " if name in ("mirage", "ui") else "XX ")
        extra = h.get("error") or ", ".join(f"{k}={v}" for k, v in h.items() if k not in ("ok", "models"))
        print(f"  {mark} {name:<9} {extra}")


def what_opens(s: Settings, *, no_open: bool) -> tuple[bool, bool]:
    """(the page in a browser, the island). After an update by itself the page isn't opened again; the island,
    which closed with the old version, is."""
    return not no_open, s.island


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto Job Applier launcher")
    parser.add_argument("--check", action="store_true", help="health check only")
    parser.add_argument("--no-open", action="store_true", help="don't open the page in a browser; the floating island still opens")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    quieter_log()
    os.environ.setdefault("AJA_FIND_JOBS_AT_START", "1")
    os.environ.setdefault("AJA_READ_PUBLIC_PAGES", "1")
    os.environ.setdefault("AJA_FIND_COMPANIES", "1")
    s = get_settings()

    if not args.check:
        build_ui(s)
    health = asyncio.run(check_services(s))
    if args.check:
        _print(health)
        return 0 if health["ready"] else 1

    mcp_proc = None
    if not health["mcp"]["ok"]:
        mcp_proc = wait_for_mcp(s)
        health = asyncio.run(check_services(s))
    if offer_embedding_model(s, health):
        health = asyncio.run(check_services(s))
    _print(health)
    if not health["ready"]:
        print("\nRequired services are down; fix the XX lines above and run again.")
        if mcp_proc:
            stop(mcp_proc)
        return 1
    second_proc = start_second_browser(s)
    if not health["mcp"].get("console"):
        print("  note: MCP lacks browser_console_messages; field inventory and handoff learning are off")

    import uvicorn

    from app.api.main import create_app

    import secrets

    token = secrets.token_urlsafe(32)  # new every launch; the link below sets it as a cookie
    url = f"http://{s.api_host}:{s.api_port}/?k={token}"
    start_practice_site(s)
    page, island = what_opens(s, no_open=args.no_open)
    if page:
        webbrowser.open(url)
    islands: list[subprocess.Popen] = []
    if island:
        threading.Thread(target=island_when_ready, args=(s, token, islands), daemon=True).start()
    print(f"\nAuto Job Applier: open {url}  (this link changes every launch; Ctrl+C to stop)")
    try:
        uvicorn.run(create_app(make_runtime, api_token=token), host=s.api_host, port=s.api_port, log_level="info",
                    loop=EVENT_LOOP)
    finally:
        for proc in islands:
            proc.terminate()
        for proc in (mcp_proc, second_proc):
            if proc:
                stop(proc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
