"""What the app is doing right now, in two to four words, for the island and Home.

One run at a time uses the agent's browser and the model, so one shared line is enough. Everything
that acts or thinks says so here; the panel reads it once a second. Nothing here is saved, and typed
values never go in: only what kind of thing is happening and the name of the box it is about.
"""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from typing import Any

KEEP = 40
_lock = threading.Lock()
_recent: deque[dict[str, Any]] = deque(maxlen=KEEP)
_seen = 0


def short(text: str, words: int = 5) -> str:
    """The first words of a label: "Why do you want to join us? *" -> "Why do you want to"."""
    clean = re.sub(r"\s+", " ", re.sub(r"[*:?]+", " ", text or "")).strip()
    parts = clean.split(" ")
    return " ".join(parts[:words]) + ("…" if len(parts) > words else "")


def say(text: str, kind: str = "do") -> None:
    """``kind``: "do" for the browser, "think" while the model works."""
    global _seen
    now = time.time()
    with _lock:
        if _recent and "ended" not in _recent[-1]:
            if _recent[-1]["text"] == text:
                return
            _recent[-1]["ended"] = now
        _seen += 1
        _recent.append({"n": _seen, "text": text, "kind": kind, "started": now})


def rest() -> None:
    """Nothing is happening: waiting for the user, or finished."""
    with _lock:
        if _recent:
            _recent[-1].setdefault("ended", time.time())


def clear() -> None:
    with _lock:
        _recent.clear()


def view() -> dict[str, Any]:
    with _lock:
        lines = [dict(x) for x in _recent]
    current = lines[-1] if lines and "ended" not in lines[-1] else None
    return {"doing": current, "activity": lines[-12:]}
