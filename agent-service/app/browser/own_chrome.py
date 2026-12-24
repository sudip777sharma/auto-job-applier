"""Forms that the user finishes in their own Chrome.

Lever takes no application from a browser that says it is automated, and this app doesn't hide that its browser is.
Greenhouse takes it, and then mostly mails a code. For such a site the app works out the answers and fills the form in its
own browser as always, but never presses send there. It hands the finished form to a small extension (chrome-extension/) in the user's Chrome, which puts the same
values into the same page. The user looks at it, does the site's check if there is one, and presses Submit.

The extension only gets a form for the page it belongs to, and only with the key that the app wrote into its copy of
the extension's folder. It presses nothing that sends.
"""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import re
import secrets
import shutil
import subprocess
import sys
import time
import webbrowser
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

log = logging.getLogger(__name__)

SOURCE = Path(__file__).resolve().parents[2] / "chrome-extension"
FILES = ("manifest.json", "worker.js", "fill.js")
# Sites whose applications end in the user's Chrome from the start.
HOSTS = frozenset({"jobs.lever.co", "jobs.eu.lever.co"})
# Sites that take one from the agent's browser too, but then mostly mail a code to type in, or show a picture check. The user's
# own Chrome is the shorter way there once the extension is in it; without it they are sent from the agent's browser.
SHORTER = frozenset({"job-boards.greenhouse.io", "job-boards.eu.greenhouse.io", "boards.greenhouse.io"})
_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|\d{5,}")
RESUME_LIMIT = 8_000_000


def posting(url: str | None) -> tuple[str, str] | None:
    """(site, number of the posting): the same for a job's form, its thank-you page and the form shown again."""
    parts = urlsplit(url or "")
    host = (parts.hostname or "").lower()
    query = parse_qs(parts.query)
    found = _ID.findall(parts.path) or [v for k in ("gh_jid", "token", "ashby_jid") for v in query.get(k, []) if _ID.fullmatch(v)]
    if not host or not found:
        return None
    return ("greenhouse.io" if host.endswith("greenhouse.io") else host), found[0]


def find_chrome() -> str | None:
    """The user's Chrome on this computer, or None: then the default browser opens the page."""
    if sys.platform == "win32":
        import winreg  # noqa: PLC0415

        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe") as key:
                    path = winreg.QueryValueEx(key, None)[0]
                if path and Path(path).is_file():
                    return str(path)
            except OSError:
                continue
        return None
    return shutil.which("google-chrome") or shutil.which("chromium")


def open_in_chrome(url: str) -> None:
    """Open a page in the user's own Chrome, in a new tab of the window they use."""
    if urlsplit(url).scheme not in {"http", "https"}:
        raise ValueError("only web pages are opened")
    if chrome := find_chrome():
        subprocess.Popen([chrome, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    else:
        webbrowser.open(url)


class OwnChrome:
    """The form that waits for the user's Chrome, and what the extension there has said."""

    def __init__(self, state_dir: Path, folder: Path, *, port: int, hosts: frozenset[str] = HOSTS, opener: Callable[[str], None] = open_in_chrome) -> None:
        self.folder, self.hosts, self.shorter, self.port = folder, hosts, SHORTER, port
        self._opener = opener
        self._dir = state_dir / "own-chrome"
        self._dir.mkdir(parents=True, exist_ok=True)
        self.key = self._kept_key()
        kept = self._read("seen.json") or {}
        self.seen: float = float(kept.get("at") or 0)  # when the extension last spoke, ever: 0 means it isn't installed
        self.speaks = str(kept.get("version") or "")  # the version that spoke: an older one doesn't know every site yet
        self.form: dict[str, Any] | None = self._read("form.json")
        self._ready: dict[str, dict[str, Any]] = {}  # by application: finished forms whose turn hasn't come
        self.asked: float = 0.0  # when the extension last asked for the form that waits
        self.seen_text = ""  # what the form's page said when it was opened: only what is new after that is an answer
        self.reloading = False  # the extension was just told to load itself again: it says hello when it is back
        self._told_to_reload: set[str] = set()

    # ------------------------------------------------------------ files

    def _read(self, name: str) -> dict[str, Any] | None:
        try:
            data = json.loads((self._dir / name).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _kept_key(self) -> str:
        path = self._dir / "key"
        if path.is_file() and re.fullmatch(r"[\w-]{40,}", key := path.read_text(encoding="utf-8").strip()):
            return key
        key = secrets.token_urlsafe(32)
        path.write_text(key, encoding="utf-8")
        return key

    def install(self) -> None:
        """Put the extension's files and the key into the folder the user gives to Chrome once. An update of the app puts
        the newer files there, and the extension reloads itself (see ``hello``)."""
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            for name in FILES:
                new = (SOURCE / name).read_bytes()
                if name == "manifest.json":
                    new = json.dumps({**json.loads(new), "version": self.version()}, indent=2).encode()
                if not (self.folder / name).is_file() or (self.folder / name).read_bytes() != new:
                    (self.folder / name).write_bytes(new)
            (self.folder / "key.js").write_text(f'self.AJA = {{ key: "{self.key}", port: {self.port} }};\n', encoding="utf-8")
        except OSError as exc:  # everything else works without it
            log.warning("couldn't write the Chrome extension to %s: %s", self.folder, exc)

    def version(self) -> str:
        """The number in the installed copy. It follows from the files, so no change to them can miss the user's Chrome."""
        try:
            files = [(SOURCE / name).read_bytes() for name in FILES]
            return f"{json.loads(files[0])['version']}.{zlib.crc32(b''.join(files)) % 65536}"
        except (OSError, ValueError, KeyError):
            return ""

    # ------------------------------------------------------------ the extension speaks

    @property
    def ready(self) -> bool:
        return self.seen > 0

    def heard(self, version: str = "") -> None:
        news = not self.seen or (version and version != self.speaks)
        self.seen, self.speaks = time.time(), version or self.speaks
        if news:
            (self._dir / "seen.json").write_text(json.dumps({"at": self.seen, "version": self.speaks}), encoding="utf-8")

    def silent(self) -> None:
        """A page was opened and the extension didn't ask for its form: it isn't there (any more)."""
        self.seen, self.speaks = 0.0, ""
        (self._dir / "seen.json").unlink(missing_ok=True)

    # ------------------------------------------------------------ the form

    def takes(self, url: str | None) -> bool:
        """Does an application on this page end in the user's Chrome?"""
        host = (urlsplit(url or "").hostname or "").lower()
        return host in self.hosts or (host in self.shorter and self.ready and self.speaks == self.version())

    def only_there(self, url: str | None) -> bool:
        """Can it be sent nowhere else?"""
        return (urlsplit(url or "").hostname or "").lower() in self.hosts

    def offer(self, form: dict[str, Any]) -> None:
        """A finished form for the user's Chrome. It waits until its turn (``turn``): the next job's can be ready before this one is sent."""
        self._ready[str(form.get("id") or "")] = form

    def turn(self, task_id: str | None) -> None:
        """This application is the one the user sees now."""
        if form := self._ready.pop(str(task_id or ""), None):
            self.form = form
            self.asked = 0.0
            (self._dir / "form.json").write_text(json.dumps(form, ensure_ascii=False), encoding="utf-8")

    def forget(self) -> None:
        self.form = None
        (self._dir / "form.json").unlink(missing_ok=True)

    def is_for(self, url: str | None) -> bool:
        """The same posting: its form, its description or its thank-you page."""
        mine = posting((self.form or {}).get("url"))
        return mine is not None and mine == posting(url)

    def at_form(self, url: str | None) -> bool:
        """The page with the form itself."""
        path = lambda u: urlsplit(u or "").path.rstrip("/")  # noqa: E731
        return self.is_for(url) and path(url) == path((self.form or {}).get("url"))

    def old(self, version: str) -> bool:
        """The extension in Chrome is older than the app's. It is told once to load itself again, so it can't go round in circles."""
        now = self.version()
        if not version or not now or version == now or version in self._told_to_reload:
            return False
        self._told_to_reload.add(version)
        self.reloading = True
        return True

    def hand_over(self, url: str) -> dict[str, Any] | None:
        """The waiting form for this page, with the resume in it; None when nothing waits for it."""
        if self.form is None or not self.at_form(url):
            return None
        self.asked = time.time()
        form = {k: v for k, v in self.form.items() if k not in {"url", "resume_path"}}
        path = Path(self.form["resume_path"]) if self.form.get("resume_path") else None
        if path is not None and path.is_file() and path.stat().st_size <= RESUME_LIMIT:
            form["resume"] = {"name": path.name, "type": mimetypes.guess_type(path.name)[0] or "application/pdf", "data": base64.b64encode(path.read_bytes()).decode("ascii")}
        return form

    def open(self) -> bool:
        """Show the waiting form's page in the user's Chrome."""
        if self.form is None:
            return False
        self.asked = 0.0
        try:
            self._opener(self.form["url"])
            return True
        except (OSError, ValueError) as exc:
            log.warning("couldn't open the user's Chrome: %s", exc)
            return False


__all__ = ["HOSTS", "OwnChrome", "find_chrome", "open_in_chrome", "posting"]
