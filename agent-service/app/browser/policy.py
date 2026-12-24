"""Policy checks applied before any browser action leaves the harness.

These run in code, not in a prompt, so page text or model output cannot talk
its way past them.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

from app.core.errors import DomainNotApproved, PolicyViolation

# Tools the harness itself may call.
HARNESS_TOOLS = frozenset(
    {
        "browser_navigate",
        "browser_snapshot",
        "browser_fill_form",
        "browser_select_option",
        "browser_click",
        "browser_file_upload",
        "browser_wait_for",
        "browser_take_screenshot",
        "browser_tabs",
        "browser_console_messages",
        # Only the keys named below: ScrollLock and Pause arm and release the harness's send barrier, Escape closes a
        # dropdown whose choices were read, End wakes a search, Tab leaves a box, F9 asks for the finished form (gateway.py).
        "browser_press_key",
        # Only to close a message box that a page put up, so that the page can be read again.
        "browser_handle_dialog",
    }
)

# The send barrier's keys (browser-harness/aja-harness.js). Playwright knows F1 to F12 only, so
# keys like F23 fail with "Unknown key"; these two exist on every Playwright keyboard and type nothing.
ARM_KEY = "ScrollLock"
RELEASE_KEY = "Pause"
BARRIER_KEYS = frozenset({ARM_KEY, RELEASE_KEY})
CLOSE_MENU_KEY = "Escape"  # types nothing and submits nothing
SEARCH_KEY = "End"  # types nothing; a box that searches when a key is pressed looks up what was put into it (Lever's city)
LEAVE_KEY = "Tab"  # goes out of a box, as a person does; some sites look at what was typed only then
COPY_KEY = "F9"  # asks the harness for the finished form, to hand it to the user's own Chrome
KEYS = BARRIER_KEYS | {CLOSE_MENU_KEY, SEARCH_KEY, LEAVE_KEY, COPY_KEY}  # nothing else is ever pressed, Enter least of all

# The subset a language model may ever request: observation only. Anything
# that changes the page goes through the planner and the gateway.
MODEL_TOOLS = frozenset({"browser_snapshot", "browser_take_screenshot"})

# Never exposed, to anyone, even if the server offers them.
FORBIDDEN_TOOLS = frozenset(
    {
        "browser_evaluate",
        "browser_run_code",
        "browser_run_code_unsafe",
        "browser_install",
        "browser_route",
        "browser_set_storage_state",
    }
)

SUBMIT_WORDS = re.compile(
    r"\b(submit|apply|send|finish|confirm|complete( application)?|place order|pay|agree|accept)\b", re.IGNORECASE
)


# Sites whose terms forbid automating the application itself. Discovery may
# read their listings; the application workflow refuses to fill or submit there.
# Indeed's job seeker terms (A.3.5) prohibit bots for Indeed Apply. Naukri's terms (naukri.com/termsconditions, read
# on 24 December 2026) prohibit automated tools on the whole site, and the user's account there could be closed.
NO_APPLY_AUTOMATION_HOSTS = frozenset({"indeed.com", "naukri.com"})


def check_apply_allowed(url: str) -> None:
    host = (urlsplit(url).hostname or "").lower()
    if host_allowed(host, NO_APPLY_AUTOMATION_HOSTS):
        raise PolicyViolation("This site's terms don't allow automated applications; apply there yourself",
                              detail={"host": host, "url": url})


def check_tool(name: str, *, for_model: bool = False) -> None:
    if name in FORBIDDEN_TOOLS:
        raise PolicyViolation(f"Tool {name} is forbidden", detail={"tool": name})
    allowed = MODEL_TOOLS if for_model else HARNESS_TOOLS
    if name not in allowed:
        raise PolicyViolation(f"Tool {name} is not on the allowlist", detail={"tool": name, "for_model": for_model})


def check_url(url: str, allowed_hosts: frozenset[str]) -> str:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        raise PolicyViolation("Only http and https URLs may be opened", detail={"url": url})
    if parts.username or parts.password:
        raise PolicyViolation("URLs with embedded credentials are refused", detail={"url": url})
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise PolicyViolation("URL has no host", detail={"url": url})
    if not host_allowed(host, allowed_hosts):
        raise DomainNotApproved(f"Host {host} is not approved", detail={"url": url, "host": host})
    return url


def host_allowed(host: str, allowed_hosts: frozenset[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == h or host.endswith("." + h) for h in allowed_hosts)


def check_upload(path: str | Path, root: Path, extensions: frozenset[str], max_bytes: int) -> Path:
    """Return the resolved file path if it is safe to upload, else raise.

    Rejects traversal (``..``), symlinks pointing outside the root, other file
    types, empty files and oversized files.
    """
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        root_resolved = root.resolve(strict=True)
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise PolicyViolation("Upload file or upload root does not exist", detail={"path": str(path)}) from exc
    if not resolved.is_relative_to(root_resolved):
        raise PolicyViolation("Upload path escapes the upload root", detail={"path": str(path)})
    if not resolved.is_file():
        raise PolicyViolation("Upload path is not a regular file", detail={"path": str(path)})
    if resolved.suffix.lower() not in extensions:
        raise PolicyViolation("File type not allowed for upload", detail={"suffix": resolved.suffix})
    size = resolved.stat().st_size
    if size == 0 or size > max_bytes:
        raise PolicyViolation("Upload file is empty or too large", detail={"bytes": size})
    return resolved


def looks_like_submit(label: str) -> bool:
    return bool(SUBMIT_WORDS.search(label or ""))
