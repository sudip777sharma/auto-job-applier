"""Open jobs from companies' own job boards, read from the public feeds those boards publish.

Greenhouse, Lever and Ashby each publish a company's open jobs as JSON, without a login, so that jobs
can be shown elsewhere:
- https://developers.greenhouse.io/job-board.html
- https://github.com/lever/postings-api
- https://developers.ashbyhq.com/reference/jobpostingapi

Only those feeds are read. Naukri, LinkedIn and Indeed are not: their terms don't allow a program to.
A few requests at a time: one per company, and one per job whose title and place fit and whose text isn't known yet.
Applying still happens on the company's own form, and nothing is sent without the user.
"""

from __future__ import annotations

import html
import json
import logging
import re
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from app.config import get_settings
from app.core.activity import short
from app.discovery.facts import job_facts
from app.llm.tasks import JobAnalysis
from app.matching.places import mentions

log = logging.getLogger(__name__)
BOARDS_FILE = Path(__file__).with_name("boards.json")
MOST_BOARDS = 800
FEEDS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{token}/jobs",  # without the texts: a tenth of the size
    "lever": "https://api.lever.co/v0/postings/{token}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{token}",
}
GREENHOUSE_JOB = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{id}"
AT_ONCE = 10
TIMEOUT = 25.0


@dataclass(frozen=True, slots=True)
class Board:
    ats: str
    token: str
    name: str = ""


@dataclass(slots=True)
class OpenJob:
    ats: str
    token: str
    id: str
    url: str
    title: str
    company: str
    location: str
    text: str
    updated: str = ""
    facts: JobAnalysis | None = None
    whole: bool = True  # False: only its line in the list is known, its text isn't

    @property
    def source(self) -> str:
        return f"{self.ats}:{self.token}"

    @property
    def form_url(self) -> str:
        """The page with the application form, on the job board's own address."""
        if self.ats == "lever":
            return self.url.rstrip("/") + "/apply"
        if self.ats == "ashby":
            return self.url.rstrip("/") + "/application"
        if board_of(self.url):
            return self.url
        # The company shows its jobs on its own site, with Greenhouse's form in a frame there. This is that form.
        return f"https://boards.greenhouse.io/embed/job_app?for={self.token}&token={self.id}"


@dataclass(slots=True)
class Search:
    jobs: list[OpenJob] = field(default_factory=list)
    looked_at: int = 0  # every open job on every board
    boards: int = 0
    failed: list[str] = field(default_factory=list)
    texts: list[OpenJob] = field(default_factory=list)  # the jobs whose text was needed, for the next time


def known_boards() -> list[Board]:
    """The companies to look at: the ones that came with the app, then the ones that a look through a long public list
    found to have jobs in the user's cities (boards.json among the app's own data on this computer)."""
    boards = [Board(**b) for b in json.loads(BOARDS_FILE.read_text(encoding="utf-8"))]
    try:
        more = json.loads((get_settings().state_dir / "boards.json").read_text(encoding="utf-8"))
        boards += [Board(b["ats"], b["token"], b.get("name") or "") for b in more if b["ats"] in FEEDS and re.fullmatch(r"[\w.%&+ -]{1,80}", b["token"])]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    once: dict[tuple[str, str], Board] = {}
    for b in boards:
        once.setdefault((b.ats, b.token.lower()), b)
    return list(once.values())[:MOST_BOARDS]


# ---------------------------------------------------------------------------- reading the three feeds


def plain(markup: str) -> str:
    """A description's text, one line per paragraph and list item."""
    text = html.unescape(markup or "")
    text = re.sub(r"<(?:br|/p|/li|/h\d|/div|/ul|/ol|/tr)[^>]*>", "\n", text, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text)).replace("\xa0", " ")
    return "\n".join(x for x in (re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()) if x)


def _greenhouse(board: Board, data: dict[str, Any]) -> Iterable[OpenJob]:
    for j in data.get("jobs") or []:
        offices = [o.get("name") or "" for o in j.get("offices") or []]
        place = (j.get("location") or {}).get("name") or ""
        yield OpenJob("greenhouse", board.token, str(j["id"]), j.get("absolute_url") or "", (j.get("title") or "").strip(),
                      board.name or j.get("company_name") or board.token, place or ", ".join(x for x in offices if x),
                      plain(j.get("content") or ""), j.get("updated_at") or "", whole="content" in j)


def _lever(board: Board, data: list[dict[str, Any]]) -> Iterable[OpenJob]:
    for j in data or []:
        cats = j.get("categories") or {}
        places = cats.get("allLocations") or [cats.get("location") or ""]
        lists = "\n".join(f"{x.get('text', '')}:\n{plain(x.get('content') or '')}" for x in j.get("lists") or [])
        text = "\n".join(x for x in (j.get("descriptionPlain") or "", lists, j.get("additionalPlain") or "") if x)
        yield OpenJob("lever", board.token, str(j["id"]), j.get("hostedUrl") or "", (j.get("text") or "").strip(),
                      board.name or board.token, "; ".join(p for p in places if p) + (" (remote)" if j.get("workplaceType") == "remote" else ""),
                      text, str(j.get("createdAt") or ""))


def _ashby(board: Board, data: dict[str, Any]) -> Iterable[OpenJob]:
    for j in data.get("jobs") or []:
        if j.get("isListed") is False:
            continue
        places = [j.get("location") or "", *[(x.get("location") if isinstance(x, dict) else x) or "" for x in j.get("secondaryLocations") or []]]
        yield OpenJob("ashby", board.token, str(j.get("id") or j.get("jobUrl")), j.get("jobUrl") or "", (j.get("title") or "").strip(),
                      board.name or board.token, "; ".join(p for p in places if p) + (" (remote)" if j.get("isRemote") else ""),
                      j.get("descriptionPlain") or plain(j.get("descriptionHtml") or ""), j.get("publishedAt") or "")


_READ = {"greenhouse": _greenhouse, "lever": _lever, "ashby": _ashby}


def _get(http: httpx.Client, url: str) -> Any:
    """The answer, asked again a little later when the server is busy."""
    for pause in (2.0, 5.0, None):
        r = http.get(url)
        if pause is None or r.status_code not in {429, 502, 503, 504}:
            break
        asked = r.headers.get("retry-after") or ""
        time.sleep(min(15.0, float(asked)) if asked.isdigit() else pause)
    r.raise_for_status()
    return r.json()


def read_board(http: httpx.Client, board: Board) -> list[OpenJob]:
    return [j for j in _READ[board.ats](board, _get(http, FEEDS[board.ats].format(token=quote(board.token, safe="%")))) if j.url and j.title]


def read_text(http: httpx.Client, job: OpenJob) -> None:
    """The text of a job that is known only from its line in the list."""
    found = next(iter(_greenhouse(Board(job.ats, job.token, job.company), {"jobs": [_get(http, GREENHOUSE_JOB.format(token=quote(job.token, safe="%"), id=job.id))]})))
    job.text, job.location, job.whole = found.text, job.location or found.location, True


# ---------------------------------------------------------------------------- which jobs are worth a look

_ENGINEER = re.compile(r"\b(?:software|backend|back[ -]end|full[ -]?stack|java|platform|application|api|services?|product|web|member of technical staff|"
                       r"mts|sde|sdet?|swe|developer|programmer)\b", re.I)
_ENGINEER_ROLE = re.compile(r"\b(?:engineer(?:ing)?|developer|programmer|sde|swe|mts|technical staff)\b", re.I)
_OTHER_ROLE = re.compile(r"\b(?:sales|support|solutions?|customer|success|marketing|recruit|design(?:er)?|account|security analyst|network|hardware|"
                         r"electrical|mechanical|civil|field|test|testing|qa|quality|sdet|automation|android|ios|mobile|frontend|front[ -]end|data (?:analyst|scientist)|"
                         r"implementation|pre-?sales|business|finance|legal|hr|people|professional services|embedded|firmware|asic|rtl|verification|"
                         r"manufacturing|supply|escalation|production support|it support|desktop|site reliability|sre|devops|machine learning|ml|research)\b", re.I)
# Levels, by the years they usually ask for. A posting's own number of years decides when it gives one.
_ABOVE = re.compile(r"\b(?:staff|principal|lead|manager|director|head|vp|president|architect|distinguished|fellow|expert|specialist|chief)\b", re.I)
_SENIOR = re.compile(r"\b(?:senior|sr\.?|iii|iv|v|[3-9])\b(?!\s*(?:years|yrs))", re.I)
_BELOW = re.compile(r"\b(?:intern(?:ship)?|apprentice|trainee|campus|graduate program|university grad)\b", re.I)


def why_not_by_title(job: OpenJob, *, cities: list[str], years: float | None, remote_ok: bool = True) -> str | None:
    """Why this job isn't for the user, as far as its line in the list says. Rules only: thousands of jobs pass through here."""
    place = job.location.lower()
    if not any(mentions(job.location, c) for c in cities):
        anywhere = remote_ok and re.search(r"\bindia\b", place) and re.search(r"\bremote\b", place)
        if cities and not anywhere:
            return "elsewhere"
    if not (_ENGINEER.search(job.title) and _ENGINEER_ROLE.search(job.title)) or _OTHER_ROLE.search(job.title):
        return "another kind of work"
    if _ABOVE.search(job.title) or (years is not None and years >= 1 and _BELOW.search(job.title)):
        return "another level"
    return None


def why_not(job: OpenJob, *, cities: list[str], years: float | None, remote_ok: bool = True) -> str | None:
    """Why this job isn't for the user, or None."""
    if why := why_not_by_title(job, cities=cities, years=years, remote_ok=remote_ok):
        return why
    if job.facts is None:
        job.facts = job_facts(job.text, title=job.title, company=job.company, location=job.location)
    low, high = job.facts.experience_min_years, job.facts.experience_max_years
    if years is not None:
        if low is not None and low > years + 1:
            return "asks for more years"
        if low is None and years < 4 and _SENIOR.search(job.title):
            return "asks for more years"
        if high is not None and high < years - 1:
            return "asks for fewer years"
    return None


def search(boards: list[Board], *, cities: list[str], years: float | None, http: httpx.Client | None = None,
           kept: Mapping[tuple[str, str], tuple[str, str, JobAnalysis | None]] | None = None, say: Callable[[str], None] | None = None) -> Search:
    """Every open job on these boards that could suit the user. Blocking: run it in a thread.

    ``kept``: jobs read before, by (source, job id): (when the company last changed the job, its text, what the rules read in it)."""
    found, client = Search(boards=len(boards)), http or httpx.Client(
        timeout=TIMEOUT, follow_redirects=True, headers={"User-Agent": "auto-job-applier (personal job search; one user)"})

    def lines(board: Board) -> tuple[Board, list[OpenJob] | None]:
        try:
            return board, read_board(client, board)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:  # one board down must not stop the rest
            log.info("board %s:%s not read: %s", board.ats, board.token, exc)
            return board, None

    fits = lambda job: why_not(job, cities=cities, years=years) is None  # noqa: E731

    def text(job: OpenJob) -> None:
        try:
            read_text(client, job)
            fits(job)  # here, while the other requests are on their way
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:  # closed a moment ago, for example
            log.info("job %s %s not read: %s", job.source, job.id, exc)

    near: list[OpenJob] = []
    try:
        with ThreadPoolExecutor(AT_ONCE) as pool:
            for n, (board, jobs) in enumerate(pool.map(lines, boards), 1):
                if say:
                    say(f"Checking {short(board.name or board.token, 3)} ({n} of {len(boards)})")
                if jobs is None:
                    found.failed.append(board.name or board.token)
                    continue
                found.looked_at += len(jobs)
                near += [j for j in jobs if why_not_by_title(j, cities=cities, years=years) is None]
            found.texts = [j for j in near if not j.whole]
            for job in found.texts:
                was = (kept or {}).get((job.source, job.id))
                if was and was[0] == job.updated:
                    job.text, job.facts, job.whole = was[1], was[2], True
            new = [j for j in found.texts if not j.whole]
            for n, _ in enumerate(pool.map(text, new), 1):
                if say:
                    say(f"Reading the jobs that fit ({n} of {len(new)})")
    finally:
        if http is None:
            client.close()
    found.texts = [j for j in found.texts if j.whole]
    found.jobs = [j for j in near if j.whole and fits(j)]
    return found


# ---------------------------------------------------------------------------- one job, from its link

_LINKS = (("greenhouse", re.compile(r"^(?:job-)?boards(?:\.eu)?\.greenhouse\.io$"), re.compile(r"^/(?P<token>[^/]+)/jobs/(?P<id>\d+)")),
          ("lever", re.compile(r"^jobs(?:\.eu)?\.lever\.co$"), re.compile(r"^/(?P<token>[^/]+)/(?P<id>[0-9a-f-]{20,})")),
          ("ashby", re.compile(r"^jobs\.ashbyhq\.com$"), re.compile(r"^/(?P<token>[^/]+)/(?P<id>[0-9a-f-]{20,})")))


def board_of(url: str) -> tuple[Board, str] | None:
    """(board, job id) when a link is a job on one of the three."""
    parts = urlsplit(url)
    for ats, host, path in _LINKS:
        if host.match(parts.hostname or "") and (m := path.match(parts.path)):
            return Board(ats, m["token"]), m["id"]
    return None
