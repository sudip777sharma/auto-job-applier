"""Remembered Next buttons: the user said this button, on this step of this site, only moves on.

A step is the page's path with ids replaced by * (so one job's step 2 is another job's step 2),
its first heading and the button's label. The answer is asked once per site and step; the
harness can still block a press (it never grants one), and the send barrier is armed for it.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

import psycopg

from app.forms.classifier import normalize_label

_ID_SEGMENT = re.compile(r"^(?=.*\d)[\w.-]+$|^[0-9a-f]{16,}$", re.I)


def step_of(url: str, heading: str, label: str) -> tuple[str, str]:
    parts = urlsplit(url or "")
    path = "/".join("*" if _ID_SEGMENT.match(seg) else seg.lower() for seg in parts.path.split("/"))
    return (parts.hostname or "").lower(), f"{path or '/'}|{normalize_label(heading or '')}|{normalize_label(label)}"


def is_approved(conn: psycopg.Connection, host: str, step: str) -> bool:
    return conn.execute("SELECT 1 FROM next_approvals WHERE host = %s AND step = %s", (host, step)).fetchone() is not None


def approve(conn: psycopg.Connection, host: str, step: str) -> None:
    conn.execute("INSERT INTO next_approvals (host, step) VALUES (%s, %s) ON CONFLICT (host, step) DO NOTHING",
                 (host, step))
    conn.commit()


def forget(conn: psycopg.Connection, host: str, step: str) -> None:
    conn.execute("DELETE FROM next_approvals WHERE host = %s AND step = %s", (host, step))
    conn.commit()
