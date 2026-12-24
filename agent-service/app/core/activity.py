"""What the app is doing right now, in two to four words, for the island and Home.

The panel shows one form at a time, so one shared line is enough. Everything that acts or thinks says so here; the
panel reads it once a second. Nothing here is saved, and typed values never go in: only what kind of thing is happening
and the name of the box it is about. Work on the next form, which nobody looks at yet, is quiet (``quietly``).
"""

from __future__ import annotations

import contextlib
import re
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextvars import ContextVar
from typing import Any

KEEP = 40
_lock = threading.Lock()
_recent: deque[dict[str, Any]] = deque(maxlen=KEEP)
_seen = 0


class Voice:
    """Whether a run in the background is heard. The run keeps its voice, so it can be turned up while it works."""

    def __init__(self) -> None:
        self.loud = False


_voice: ContextVar[Voice | None] = ContextVar("activity_voice", default=None)


@contextlib.contextmanager
def quietly(voice: Voice) -> Iterator[None]:
    """Everything started in here, tasks and threads too, says nothing until ``voice.loud``."""
    token = _voice.set(voice)
    try:
        yield
    finally:
        _voice.reset(token)


def _quiet() -> bool:
    voice = _voice.get()
    return voice is not None and not voice.loud


def short(text: str, words: int = 5) -> str:
    """The first words of a label: "Why do you want to join us? *" -> "Why do you want to"."""
    clean = re.sub(r"\s+", " ", re.sub(r"[*:?]+", " ", text or "")).strip()
    parts = clean.split(" ")
    return " ".join(parts[:words]) + ("…" if len(parts) > words else "")


def say(text: str, kind: str = "do") -> None:
    """``kind``: "do" for the browser, "think" while the model works."""
    global _seen
    if _quiet():
        return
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
    if _quiet():
        return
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
