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

    # Only files inside this directory may ever be uploaded to a website.
    upload_root: Path = PROJECT_ROOT / "data" / "private" / "uploads"
    upload_extensions: frozenset[str] = frozenset({".pdf", ".doc", ".docx"})
    upload_max_bytes: int = 5 * 1024 * 1024

    # Hosts the agent may navigate to. Subdomains of an entry are allowed.
    allowed_hosts: frozenset[str] = Field(
        default=frozenset({"127.0.0.1", "localhost"}),
    )

    tool_timeout_seconds: float = 30.0


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
