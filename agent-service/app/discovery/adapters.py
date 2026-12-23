"""Site adapters: turn accessibility snapshots into job listings and postings.

Generic logic lives in GenericAdapter. Site adapters override only what the
site does differently (search URL, which links are job links, job ids).
Selectors here are written against public URL formats; see
docs/COMPATIBILITY.md for what has and hasn't been checked on live pages.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, quote_plus, urljoin, urlsplit

from app.browser.snapshot import AriaNode, PageSnapshot

_JOB_WORDS = re.compile(
    r"\b(engineer|developer|programmer|architect|analyst|scientist|manager|lead|intern|consultant|specialist|"
    r"administrator|designer|tester|sde|qa|devops|sre|associate)\b", re.I)
_APPLY = re.compile(r"\b(apply|easy apply|apply now|apply on company site|i'?m interested)\b", re.I)
_CAN_APPLY = re.compile(_APPLY.pattern + r"|\bsubmit (?:my |your )?application\b", re.I)
_LOGIN = re.compile(r"\b(sign in|log in|login)\b", re.I)
# Challenge pages are recognised by their structure (page title, headings,
# dialogs, the challenge widget's frame or checkbox), never by words in body
# text: a job description may well say "Cloudflare" or "CAPTCHA".
_CHALLENGE = re.compile(r"\b(captcha|verify you are human|verifying you are human|are you a robot|i'?m not a robot|"
                        r"unusual traffic|security check|press and hold|checking your browser|just a moment|"
                        r"human verification|attention required|access denied|request blocked)\b", re.I)
_CHALLENGE_FRAME = re.compile(r"captcha|turnstile|challenges\.cloudflare\.com|arkoselabs|funcaptcha|"
                              r"perimeterx|px-captcha|datadome|geo\.captcha-delivery", re.I)
# Google's logo for the reCAPTCHA that scores visitors in the background. It asks nothing, so it
# doesn't stop a run. If it does want a check, a second frame (bframe) becomes visible.
_BADGE_FRAME = re.compile(r"/recaptcha/(?:api2|enterprise)/anchor\?(?:[^#]*&)?size=invisible\b", re.I)
_CHALLENGE_ROLES = frozenset({"heading", "dialog", "alertdialog", "checkbox", "iframe", "alert"})
_LOCATION = re.compile(r"\b(remote|hybrid|bengaluru|bangalore|pune|hyderabad|chennai|mumbai|delhi|noida|gurgaon|"
                       r"gurugram|kolkata|ahmedabad|india)\b", re.I)


_CLOSED = re.compile(r"no longer (?:open|available|active|accepting|exists?)|(?:job|position|role|posting|vacancy) (?:is|has been|was) "
                     r"(?:closed|filled|expired|removed)|has expired|(?:job|page) not found|"
                     r"couldn.?t find (?:anything|this|that|the) |(?:page|job) you(?:.re| are| were) looking for", re.I)


@dataclass(frozen=True, slots=True)
class JobListing:
    source: str
    source_job_id: str
    url: str
    title: str
    company: str = ""
    location: str = ""
    snippet: str = ""


@dataclass(slots=True)
class JobPosting:
    url: str
    title: str
    company: str
    location: str
    description: str
    apply_ref: str | None = None
    apply_label: str | None = None
    apply_url: str | None = None
    page_title: str = ""  # the document's <title>; it often names the company when the page doesn't


@dataclass(frozen=True, slots=True)
class Blocker:
    kind: str  # 'challenge' | 'login'
    detail: str


def _texts(node: AriaNode) -> list[str]:
    out = []
    for n in node.walk():
        if n.name and n.role not in {"img"}:
            out.append(n.name)
        out.extend(n.texts)
        if n.value and n.role in {"paragraph", "generic", "listitem", "text"}:
            out.append(n.value)
    return [t.strip() for t in out if t and t.strip()]


def _path(url: str) -> str:
    parts = urlsplit(url)
    return f"{(parts.hostname or '').removeprefix('www.')}{parts.path.rstrip('/')}".lower()


def _container_of(snap: PageSnapshot, link: AriaNode) -> AriaNode:
    """Nearest listitem/article/row around a link; the link itself if none."""
    best = link

    def search(node: AriaNode, stack: list[AriaNode]) -> bool:
        nonlocal best
        if node is link:
            for anc in reversed(stack):
                if anc.role in {"listitem", "article", "row", "region"}:
                    best = anc
                    break
            return True
        return any(search(c, stack + [node]) for c in node.children)

    for root in snap.roots:
        if search(root, []):
            break
    return best


def _is_badge(frame: AriaNode) -> bool:
    return bool(_BADGE_FRAME.search(frame.base_uri or "")) and not any(n.role in {"checkbox", "button"} for n in frame.walk())


@dataclass
class GenericAdapter:
    source: str = "generic"
    hosts: tuple[str, ...] = ()
    max_listings: int = 40
    notes: list[str] = field(default_factory=list)

    def matches(self, url: str) -> bool:
        host = (urlsplit(url).hostname or "").lower()
        return any(host == h or host.endswith("." + h) for h in self.hosts)

    def search_url(self, query: str, location: str = "") -> str | None:
        return None

    def is_job_link(self, url: str, name: str) -> bool:
        return bool(_JOB_WORDS.search(name)) and 4 <= len(name) <= 120

    def job_id(self, url: str) -> str:
        parts = urlsplit(url)
        return f"{parts.hostname}{parts.path}".rstrip("/")

    def detect_blocker(self, snap: PageSnapshot) -> Blocker | None:
        if _CHALLENGE.search(snap.title or ""):
            return Blocker("challenge", "The site is showing a human check")
        for n in snap.nodes():
            if n.role == "iframe" and _CHALLENGE_FRAME.search(f"{n.name} {n.base_uri or ''}") and not _is_badge(n):
                return Blocker("challenge", "The site is showing a human check")
            if n.role in _CHALLENGE_ROLES and _CHALLENGE.search(" ".join(x for x in (n.name, n.value or "") if x)):
                return Blocker("challenge", "The site is showing a human check")
        if any(f.role == "textbox" and "password" in f.label.lower() for f in snap.form_fields()):
            return Blocker("login", "The site is asking you to sign in")
        return None

    def not_that_job(self, asked: str, snap: PageSnapshot) -> str | None:
        """Why the page that ``asked`` opened isn't that one job, in words for the user; None if it is.

        A closed job usually sends the browser to the company's list. The user chose one job, so the
        app says what happened and never picks another one from the list.
        """
        landed = snap.url or asked
        moved = _path(landed) != _path(asked) and (_path(asked).rsplit("/", 1)[-1] not in landed)
        can_apply = any(n.role in {"button", "link"} and n.name and _CAN_APPLY.search(n.name) for n in snap.nodes()) or \
            sum(f.role in {"textbox", "combobox"} for f in snap.form_fields()) >= 2
        lists_jobs = len(self.extract_listings(snap)) >= 2
        if (moved or not can_apply) and _CLOSED.search(snap.text_content()):
            return "That job is closed: the site says it is no longer open"
        if moved and (lists_jobs or not can_apply):
            return "That job seems to be closed: the link now opens a different page"
        if lists_jobs and not can_apply:
            return "That link opens a list of jobs, not one job. Paste the link of the job you want"
        return None

    def extract_listings(self, snap: PageSnapshot) -> list[JobListing]:
        base = snap.url or ""
        seen: set[str] = set()
        out: list[JobListing] = []
        for node in snap.nodes():
            if node.role != "link" or not node.url or not node.name:
                continue
            url = urljoin(base, node.url)
            if not url.startswith(("http://", "https://")) or not self.is_job_link(url, node.name):
                continue
            jid = self.job_id(url)
            if jid in seen:
                continue
            seen.add(jid)
            box = _container_of(snap, node)
            texts = [t for t in _texts(box) if t != node.name]
            company = next((t for t in texts if 1 < len(t) <= 60 and not _LOCATION.search(t)
                            and not re.search(r"\d", t) and not _JOB_WORDS.search(t)), "")
            location = next((t for t in texts if _LOCATION.search(t) and len(t) <= 80), "")
            out.append(JobListing(self.source, jid, url, node.name.strip(), company, location,
                                  " ".join(texts)[:400]))
            if len(out) >= self.max_listings:
                break
        return out

    def extract_posting(self, snap: PageSnapshot) -> JobPosting:
        headings = [n for n in snap.nodes() if n.role == "heading" and n.name]
        h1 = next((h for h in headings if h.level == 1), headings[0] if headings else None)
        main = next((n for n in snap.nodes() if n.role == "main"), None)
        body = _texts(main) if main else [t for t in snap.text_content().splitlines() if t.strip()]
        apply_nodes = [n for n in snap.nodes() if n.role in {"button", "link"} and n.ref and n.name and _APPLY.search(n.name)]
        apply = apply_nodes[0] if apply_nodes else None
        location = next((t for t in body[:30] if _LOCATION.search(t) and len(t) <= 80), "")
        return JobPosting(
            url=snap.url or "", title=h1.name if h1 else (snap.title or ""), company="", location=location,
            description="\n".join(body)[:12000], apply_ref=apply.ref if apply else None,
            apply_label=apply.name if apply else None,
            apply_url=urljoin(snap.url or "", apply.url) if apply and apply.url else None,
            page_title=snap.title or "",
        )


class NaukriAdapter(GenericAdapter):
    def __init__(self) -> None:
        super().__init__(source="naukri", hosts=("naukri.com",))

    def search_url(self, query: str, location: str = "") -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", query.lower()).strip("-") or "jobs"
        loc = re.sub(r"[^a-z0-9]+", "-", location.lower()).strip("-")
        return f"https://www.naukri.com/{slug}-jobs" + (f"-in-{loc}" if loc else "")

    def is_job_link(self, url: str, name: str) -> bool:
        return "/job-listings-" in url and len(name) >= 3

    def job_id(self, url: str) -> str:
        m = re.search(r"-(\d{6,})(?:\?|$)", urlsplit(url).path + "?")
        return m.group(1) if m else super().job_id(url)


class IndeedAdapter(GenericAdapter):
    def __init__(self) -> None:
        super().__init__(source="indeed", hosts=("indeed.com",))

    def search_url(self, query: str, location: str = "") -> str:
        return f"https://in.indeed.com/jobs?q={quote_plus(query)}&l={quote_plus(location)}"

    def is_job_link(self, url: str, name: str) -> bool:
        parts = urlsplit(url)
        return ("jk" in parse_qs(parts.query) or "/viewjob" in parts.path) and len(name) >= 3

    def job_id(self, url: str) -> str:
        jk = parse_qs(urlsplit(url).query).get("jk")
        return jk[0] if jk else super().job_id(url)


# Applicant tracking systems behind many company career pages. Hosts only;
# their forms go through the generic form engine.
ATS_HOSTS = ("greenhouse.io", "lever.co", "myworkdayjobs.com", "smartrecruiters.com", "ashbyhq.com",
             "workable.com", "icims.com", "successfactors.com", "taleo.net", "zohorecruit.com", "keka.com",
             "darwinbox.in", "freshteam.com")

ADAPTERS: list[GenericAdapter] = [NaukriAdapter(), IndeedAdapter()]


def adapter_for(url: str) -> GenericAdapter:
    for a in ADAPTERS:
        if a.matches(url):
            return a
    host = (urlsplit(url).hostname or "").lower()
    source = "ats" if any(host == h or host.endswith("." + h) for h in ATS_HOSTS) else "company_site"
    return GenericAdapter(source=source, hosts=(host,))
