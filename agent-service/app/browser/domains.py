"""User-approved domains for the agent's browser.

Nothing is approved by default except the local test server. Job boards and
ATS hosts are offered as suggestions; the user approves each one once.
"""

from __future__ import annotations

import psycopg

from app.discovery.adapters import ATS_HOSTS

ALWAYS_ALLOWED = frozenset({"127.0.0.1", "localhost"})
SUGGESTED = ("naukri.com", "indeed.com", "instahyre.com", "google.com") + ATS_HOSTS


def normalize_host(host: str) -> str:
    host = host.strip().lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    if not host or "/" in host or ":" in host or " " in host or "." not in host:
        raise ValueError(f"not a bare host name: {host!r}")
    return host


def approved_hosts(conn: psycopg.Connection) -> frozenset[str]:
    rows = conn.execute("SELECT host FROM domains WHERE status = 'approved'").fetchall()
    return ALWAYS_ALLOWED | {r["host"] for r in rows}


def set_domain(conn: psycopg.Connection, host: str, status: str, note: str = "") -> str:
    if status not in {"approved", "blocked", "pending"}:
        raise ValueError(status)
    host = normalize_host(host)
    conn.execute(
        """INSERT INTO domains (host, status, note) VALUES (%s, %s, %s)
           ON CONFLICT (host) DO UPDATE SET status = EXCLUDED.status, note = EXCLUDED.note, decided_at = now()""",
        (host, status, note))
    conn.commit()
    return host


def list_domains(conn: psycopg.Connection) -> list[dict]:
    return conn.execute("SELECT host, status, note, decided_at FROM domains ORDER BY host").fetchall()
