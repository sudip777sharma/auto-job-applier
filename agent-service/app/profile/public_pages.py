"""What the user's own public pages say about their work: GitHub, and the portfolio site.

Read without signing in, and only for the name in the user's saved GitHub link and for the saved portfolio address. What
they say goes where the app already looks:
- a LinkedIn or portfolio link that the app was never told becomes a fact,
- each of the user's own repositories becomes a project with the languages it is written in. It has no dates, so it is
  never paid work and never adds to years of experience,
- its description and the start of its README can be quoted when a form asks about a project.
Copied, never reworded: no model takes part. The user sees it all on the Memory page and can forget any of it for good.
"""

from __future__ import annotations

import html
import json
import logging
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
import psycopg

from app.discovery.facts import skills_in
from app.profile.models import CandidateFact, FactKey, FactStatus, shape_problem
from app.profile.store import ProfileItem, save_item
from app.rag.embed import Embedder
from app.rag.extract import ExtractionError
from app.rag.store import ingest_document
from app.storage import repository as repo

log = logging.getLogger(__name__)

API = "https://api.github.com"
AGAIN_AFTER = timedelta(days=7)
MOST_REPOS = 8  # two more requests for each; without signing in GitHub answers 60 an hour
README_CHARS = 2500
SOURCE = "github:"
_USER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_NOT_USERS = frozenset({"topics", "orgs", "features", "about", "login", "settings", "marketplace", "sponsors", "explore"})
_LINKEDIN = re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/in/[^\s\"'<>?#]+", re.I)
_PAGE_LIMIT = 1_500_000
# What GitHub calls a language, where the user's skill has another name.
_LANGUAGE = {"Jupyter Notebook": "Python", "PLpgSQL": "PostgreSQL", "Dockerfile": "Docker", "SCSS": "CSS", "Sass": "CSS", "Less": "CSS"}
_SMALL_SHARE = 0.05  # a language with less of the code than this is a leftover, not a skill
_TECH_HEADING = re.compile(r"\b(?:tech(?:nolog(?:y|ies))?|stack|built with|tools?(?: used)?)\b", re.I)


@dataclass(frozen=True, slots=True)
class Repo:
    name: str
    url: str
    description: str = ""
    skills: tuple[str, ...] = ()
    readme: str = ""  # plain text


@dataclass(slots=True)
class Pages:
    user: str = ""
    about: str = ""
    links: dict[FactKey, tuple[str, str]] = field(default_factory=dict)  # the address, and where it was found
    repos: list[Repo] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def github_user(url: str | None) -> str | None:
    """The name in "https://github.com/name", also when the link goes on to a repository."""
    parts = urlsplit(url or "")
    first = parts.path.strip("/").split("/")[0]
    return first if (parts.hostname or "").lower() in {"github.com", "www.github.com"} and _USER.match(first) and first.lower() not in _NOT_USERS else None


# --------------------------------------------------------------------------- reading


def readme_text(markdown: str) -> str:
    """A README as plain lines: no badges, code, tables or link addresses."""
    text = re.sub(r"```.*?(?:```|\Z)", "", markdown, flags=re.S)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)  # pictures and badges
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = html.unescape(re.sub(r"<[^>]{1,300}>", " ", text))
    lines = []
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:#{1,6}|>|[-*+]|\d+[.)])\s+", "", line)
        line = re.sub(r"[*_`~]{1,3}(?=\S)|(?<=\S)[*_`~]{1,3}", "", line)
        line = re.sub(r"\s+", " ", line).strip(" |")
        if re.search(r"\w{2}", line) and not re.fullmatch(r"[\s|:=-]+", line):
            lines.append(line)
    return "\n".join(lines)[:README_CHARS].rsplit("\n", 1)[0] if len("\n".join(lines)) > README_CHARS else "\n".join(lines)


def _tech_lines(markdown: str) -> str:
    """What stands under "Tech stack" or "Built with". Names elsewhere in a README can be about something else."""
    out, under = [], False
    for line in re.sub(r"```.*?(?:```|\Z)", "", markdown, flags=re.S).splitlines():
        heading = re.match(r"\s*#{1,6}\s+(.*)|\s*\*\*([^*]{2,60})\*\*:?\s*$", line)
        if heading:
            under = bool(_TECH_HEADING.search(heading.group(1) or heading.group(2) or ""))
        elif under or re.match(r"\s*(?:[-*+]\s+)?\**(?:tech(?:nolog(?:y|ies))?(?: stack)?|built with|stack)\**\s*:", line, re.I):
            out.append(line)
    return "\n".join(out)


def _skills(languages: dict[str, int], topics: list[str], readme: str) -> tuple[str, ...]:
    whole = sum(languages.values()) or 1
    main = [_LANGUAGE.get(name, name) for name, size in sorted(languages.items(), key=lambda x: -x[1]) if size / whole >= _SMALL_SHARE]
    named = skills_in(" , ".join([t.replace("-", " ") for t in topics]) + "\n" + _tech_lines(readme))
    known = [x for name in main for x in (skills_in(name) or [])]
    return tuple(dict.fromkeys([*known, *named]))[:20]


def _get(http: httpx.Client, path: str, **kwargs: Any) -> httpx.Response:
    return http.get(f"{API}{path}", headers={"Accept": "application/vnd.github+json", "User-Agent": "auto-job-applier", **kwargs.pop("headers", {})}, **kwargs)


def read_github(http: httpx.Client, user: str) -> Pages:
    pages = Pages(user=user)
    answer = _get(http, f"/users/{user}")
    if answer.status_code == 404:
        pages.problems.append(f"GitHub knows no one called {user}")
        return pages
    if answer.status_code in {403, 429}:
        pages.problems.append("GitHub asked me to come back later")
        return pages
    answer.raise_for_status()
    who = answer.json()
    pages.about = " ".join(str(who.get(k) or "").strip() for k in ("name", "bio")).strip()
    social = _get(http, f"/users/{user}/social_accounts")
    shown = [str(x.get("url") or "") for x in social.json()] if social.status_code == 200 else []
    if found := next((m.group(0) for x in [*shown, str(who.get("blog") or ""), str(who.get("bio") or "")] if (m := _LINKEDIN.search(x))), None):
        pages.links[FactKey.LINKEDIN_URL] = (found.rstrip("/"), "github:profile")
    blog = str(who.get("blog") or "").strip()
    if blog and not _LINKEDIN.search(blog):
        blog = blog if "://" in blog else f"https://{blog}"
        if shape_problem(FactKey.PORTFOLIO_URL, blog) is None:
            pages.links[FactKey.PORTFOLIO_URL] = (blog, "github:profile")

    listed = _get(http, f"/users/{user}/repos", params={"per_page": 100, "sort": "pushed", "type": "owner"})
    listed.raise_for_status()
    own = [r for r in listed.json() if not r.get("fork") and not r.get("private") and r.get("size") and str(r.get("name", "")).lower() != user.lower()]
    # What says something about itself first, then the latest.
    own.sort(key=lambda r: (bool(r.get("description")), int(r.get("stargazers_count") or 0) > 0, str(r.get("pushed_at") or "")), reverse=True)
    for r in own[:MOST_REPOS]:
        name = str(r["name"])
        languages = _get(http, f"/repos/{user}/{name}/languages")
        readme = _get(http, f"/repos/{user}/{name}/readme", headers={"Accept": "application/vnd.github.raw+json"})
        if languages.status_code in {403, 429}:
            pages.problems.append("GitHub asked me to come back later, so I read only some of your projects")
            break
        raw = readme.text if readme.status_code == 200 else ""
        pages.repos.append(Repo(name, str(r.get("html_url") or f"https://github.com/{user}/{name}"), str(r.get("description") or "").strip(),
                                _skills(languages.json() if languages.status_code == 200 else {}, list(r.get("topics") or []), raw), readme_text(raw)))
    return pages


def read_site(http: httpx.Client, url: str) -> dict[FactKey, tuple[str, str]]:
    """The LinkedIn and GitHub links on the user's own site."""
    host = (urlsplit(url).hostname or "").lower()
    if "." not in host or re.fullmatch(r"[\d.]+", host):  # a site, not something on this computer or network
        return {}
    answer = http.get(url, headers={"User-Agent": "auto-job-applier"})
    if answer.status_code != 200 or len(answer.content) > _PAGE_LIMIT:
        return {}
    links: dict[FactKey, tuple[str, str]] = {}
    hrefs = [urljoin(url, html.unescape(x)) for x in re.findall(r"href\s*=\s*[\"']([^\"']+)[\"']", answer.text, re.I)]
    if one := next((m.group(0) for x in hrefs if (m := _LINKEDIN.match(x))), None):
        links[FactKey.LINKEDIN_URL] = (one.rstrip("/"), f"site:{host}")
    names = {n for x in hrefs if (n := github_user(x))}
    if len(names) == 1:  # links to other people's code say nothing about who the user is
        links[FactKey.GITHUB_URL] = (f"https://github.com/{names.pop()}", f"site:{host}")
    return links


# --------------------------------------------------------------------------- keeping


class State:
    """When the pages were read, and which projects the user doesn't want back."""

    def __init__(self, folder: Path) -> None:
        self._path = folder / "public_pages.json"

    def read(self) -> dict[str, Any]:
        try:
            return json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def write(self, **values: Any) -> dict[str, Any]:
        now = {**self.read(), **values}
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(now, ensure_ascii=False, indent=1), encoding="utf-8")
        return now


def _saved(conn: psycopg.Connection, key: FactKey) -> str | None:
    row = conn.execute("SELECT value FROM candidate_facts WHERE key = %s AND superseded_at IS NULL", (key.value,)).fetchone()
    return str(row["value"]) if row else None


def is_due(conn: psycopg.Connection, state: State, *, now: datetime | None = None) -> bool:
    github, site, last = _saved(conn, FactKey.GITHUB_URL), _saved(conn, FactKey.PORTFOLIO_URL), state.read()
    if not github and not site:
        return False
    if [github, site] != last.get("of"):
        return True
    try:
        return (now or datetime.now(timezone.utc)) - datetime.fromisoformat(last["read_at"]) > AGAIN_AFTER
    except (KeyError, ValueError, TypeError):
        return True


def _document(repo_: Repo) -> str:
    name = re.sub(r"[-_.]+", " ", repo_.name).strip().upper()
    about = [f"{repo_.name}, my own project on GitHub. {repo_.description}".strip()]
    if repo_.skills:
        about.append(f"Made with {', '.join(repo_.skills)}.")
    return "\n".join([name, *about, repo_.readme]).strip() + "\n"


def keep(conn: psycopg.Connection, pages: Pages, *, store_root: Path, embedder: Embedder | None, skip: frozenset[str] = frozenset(),
         gone: frozenset[str] = frozenset()) -> dict[str, int]:
    """Put what was read where the app looks for it. What the user said, or removed, always wins over what a page says."""
    links = 0
    for key, (value, source) in pages.links.items():
        never_told = conn.execute("SELECT 1 FROM candidate_facts WHERE key = %s", (key.value,)).fetchone() is None
        if never_told and key.value not in gone and shape_problem(key, value) is None:
            repo.save_fact(conn, CandidateFact(key=key, value=value, status=FactStatus.VERIFIED, source=source))
            links += 1
    if not pages.repos:
        conn.commit()
        return {"projects": 0, "links": links}
    kept: list[int] = []
    conn.execute("DELETE FROM profile_items WHERE source LIKE %s", (f"{SOURCE}%",))
    for one in pages.repos:
        if one.name in skip:
            continue
        document = None
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / f"{re.sub(r'[^A-Za-z0-9._-]', '-', one.name)}.md"
            path.write_text(_document(one), encoding="utf-8")
            try:
                document = ingest_document(conn, path, kind="project", title=f"GitHub: {one.name}", store_root=store_root, embedder=embedder).document_id
                kept.append(document)
            except ExtractionError as exc:
                log.info("no text to keep from %s: %s", one.name, exc)
        save_item(conn, ProfileItem(kind="project", title=one.name[:200], description=one.description[:4000], skills=list(one.skills), url=one.url,
                                    status=FactStatus.VERIFIED, source=f"{SOURCE}{one.name}", document_id=document))
    # An older text of the same project, and a project that is gone, are not quoted any more.
    conn.execute("UPDATE documents SET archived = NOT (id = ANY(%s)) WHERE kind = 'project' AND title LIKE 'GitHub: %%'", (kept,))
    conn.commit()
    return {"projects": len([r for r in pages.repos if r.name not in skip]), "links": links}


def read_and_keep(conn: psycopg.Connection, state: State, *, store_root: Path, embedder: Embedder | None,
                  http: httpx.Client | None = None) -> dict[str, Any]:
    """Read the pages now. What can't be read is said, and what was read before stays."""
    github, site, last = _saved(conn, FactKey.GITHUB_URL), _saved(conn, FactKey.PORTFOLIO_URL), state.read()
    own = http or httpx.Client(timeout=20, follow_redirects=True)
    pages, links = Pages(), {}
    try:
        if site:
            try:
                links = read_site(own, site)
            except (httpx.HTTPError, ValueError) as exc:
                log.info("the portfolio site couldn't be read: %s", exc)
                pages.problems.append("I couldn't open your portfolio site")
        user = github_user(github) or github_user(links.get(FactKey.GITHUB_URL, ("",))[0])
        if user:
            try:
                before, pages = pages.problems, read_github(own, user)
                pages.problems[:0] = before
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                log.info("GitHub couldn't be read: %s", exc)
                pages.problems.append("I couldn't reach GitHub")
        shown = pages.links.get(FactKey.PORTFOLIO_URL, ("",))[0]
        if not site and shown and FactKey.LINKEDIN_URL not in pages.links:  # GitHub names the site, and the site may name LinkedIn
            try:
                links = read_site(own, shown)
            except (httpx.HTTPError, ValueError) as exc:
                log.info("the site named on GitHub couldn't be read: %s", exc)
        pages.links = {**pages.links, **links}
        done = keep(conn, pages, store_root=store_root, embedder=embedder, skip=frozenset(last.get("skip") or []), gone=frozenset(last.get("gone") or []))
    finally:
        if http is None:
            own.close()
    log.info("read the user's public pages: %s, %s", done, pages.problems)
    # With a problem it is tried again at the next start.
    return state.write(user=pages.user or last.get("user", ""), problem="; ".join(pages.problems),
                       **({} if pages.problems else {"of": [_saved(conn, FactKey.GITHUB_URL), _saved(conn, FactKey.PORTFOLIO_URL)]}),
                       read_at=datetime.now(timezone.utc).isoformat())


def projects(conn: psycopg.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT id, title, description, skills, url FROM profile_items WHERE source LIKE %s ORDER BY id", (f"{SOURCE}%",)).fetchall()]


def forget_project(conn: psycopg.Connection, state: State, item_id: int) -> bool:
    """Gone, and it doesn't come back with the next reading."""
    row = conn.execute("DELETE FROM profile_items WHERE id = %s AND source LIKE %s RETURNING title, document_id", (item_id, f"{SOURCE}%")).fetchone()
    if row is None:
        return False
    conn.execute("UPDATE documents SET archived = TRUE WHERE id = %s", (row["document_id"],))
    conn.commit()
    state.write(skip=sorted({*(state.read().get("skip") or []), row["title"]}))
    return True
