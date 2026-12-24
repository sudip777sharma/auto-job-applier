"""Typed runtime configuration, read from environment variables or `.env`.

All settings are prefixed with ``AJA_`` (Auto Job Applier). Defaults match the
local Windows setup described in the README; override them per machine.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

AGENT_SERVICE_ROOT = Path(__file__).resolve().parent.parent
PROJECT_ROOT = AGENT_SERVICE_ROOT.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AJA_",
        env_file=AGENT_SERVICE_ROOT / ".env",
        extra="ignore",
    )

    mcp_url: str = "http://127.0.0.1:8931/mcp"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen3:4b"
    database_url: str = "postgresql://localhost:5432/auto_job_applier"

    # Controlled document store. Originals are copied here (read-only) on
    # ingestion, and only files inside it may ever be uploaded to a website.
    upload_root: Path = PROJECT_ROOT / "data" / "private" / "documents"
    screenshot_dir: Path = PROJECT_ROOT / "data" / "private" / "screenshots"
    browser_profile_dir: Path = PROJECT_ROOT / "browser" / "profiles" / "agent"
    # Durable records that must survive a crash, e.g. "a submit click was attempted".
    state_dir: Path = PROJECT_ROOT / "data" / "private" / "state"
    harness_script: Path = AGENT_SERVICE_ROOT / "browser-harness" / "aja-harness.js"
    # The app's copy of chrome-extension/, with its key in it: the folder the user gives to their own Chrome, once.
    chrome_extension_dir: Path = PROJECT_ROOT / "data" / "private" / "chrome-extension"
    # Output of the processes the launcher starts (Playwright MCP). May name sites visited.
    log_dir: Path = PROJECT_ROOT / "data" / "private" / "logs"
    ui_dist: Path = PROJECT_ROOT / "ui" / "dist"
    embedding_model: str = "all-minilm"
    # Let the model guess what a box with an unfamiliar label means. Off: slow and mostly wrong with qwen3:4b.
    guess_fields: bool = False
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    mcp_port: int = 8931
    # The agent's second browser, with a profile of its own: it fills the next chosen form while the user looks at the
    # current one. AJA_SECOND_BROWSER=0 fills them one after another.
    second_browser: bool = True
    second_mcp_port: int = 8932
    mcp_log_name: str = "browser.log"
    upload_extensions: frozenset[str] = frozenset({".pdf", ".doc", ".docx"})
    upload_max_bytes: int = 5 * 1024 * 1024

    # Hosts allowed before any approvals are loaded from the domains table.
    allowed_hosts: frozenset[str] = Field(default=frozenset({"127.0.0.1", "localhost"}))

    tool_timeout_seconds: float = 30.0

    # The one-screen flow. The practice job is a made-up job and form that the launcher
    # serves from test-pages/practice on this port, so the whole flow can run without
    # sending anything to a company.
    practice_port: int = 8766
    # The floating island (app/island.py): a small always-on-top window for the one-screen flow.
    # AJA_ISLAND=0 keeps the panel in the browser page only.
    island: bool = True
    # Look for jobs that fit when the app starts, if the last look was more than half a day ago. It only reads
    # companies' public job feeds. The launcher turns it on; AJA_FIND_JOBS_AT_START=0 keeps it off.
    find_jobs_at_start: bool = False
    # Look through a long public list of companies for ones with jobs in the user's cities, a few requests at a time
    # (app/discovery/scout.py). The launcher turns it on; AJA_FIND_COMPANIES=0 keeps it off.
    find_companies: bool = False
    # Read the user's own GitHub and portfolio site once a week, without signing in (app/profile/public_pages.py). The
    # launcher turns it on; AJA_READ_PUBLIC_PAGES=0 keeps it off.
    read_public_pages: bool = False
    # Off until the user turns it on: real job sites are read and scored, not filled.
    fill_real_sites: bool = False

    @property
    def mcp_log(self) -> Path:
        return self.log_dir / self.mcp_log_name

    def for_second_browser(self) -> "Settings":
        """The same, for the service of the second browser."""
        return self.model_copy(update={"mcp_port": self.second_mcp_port, "mcp_url": f"http://127.0.0.1:{self.second_mcp_port}/mcp", "mcp_log_name": "browser-2.log",
                                       "browser_profile_dir": self.browser_profile_dir.with_name(f"{self.browser_profile_dir.name}-2")})

    @property
    def practice_url(self) -> str:
        return f"http://127.0.0.1:{self.practice_port}/apply.html"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
