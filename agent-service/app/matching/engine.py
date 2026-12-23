"""Candidate-job matching and resume selection.

The model extracts the job's requirements (app.llm.tasks.analyze_job); code
computes the score from verified candidate data. Every number in the result
comes with the reason that produced it, so a score is never unexplained.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.llm.tasks import JobAnalysis
from app.matching.places import mentions

# Skill aliases so "Spring Boot" matches "springboot" and "Postgres" matches "PostgreSQL".
_ALIASES = {
    "springboot": "spring boot", "postgres": "postgresql", "js": "javascript", "ts": "typescript",
    "k8s": "kubernetes", "node": "node.js", "nodejs": "node.js", "reactjs": "react", "react.js": "react",
    "golang": "go", "rest": "rest apis", "rest api": "rest apis", "restful apis": "rest apis",
    "rest api design": "rest apis", "rest api development": "rest apis", "restful": "rest apis", "restful services": "rest apis",
    "spring framework": "spring", "spring mvc": "spring", "microservice": "microservices", "microservices architecture": "microservices",
    "github": "git", "gitlab": "git", "core java": "java", "ci cd": "ci/cd", "node js": "node.js", "html5": "html", "css3": "css",
    "data structures and algorithms": "data structures", "dsa": "data structures", "object oriented programming": "oop",
    "distributed systems": "system design", "generative ai": "llms", "genai": "llms", "llm integration": "llms", "llm": "llms",
}

# Every engineer's basics: resumes rarely name them, so a posting that does says nothing about the fit.
_BASICS = frozenset({"oop", "data structures", "algorithms", "design patterns", "concurrency", "agile", "git", "system design", "linux"})
# Naming one of these means knowing the other. Only for matching: nothing is ever written on a form from this.
_KNOWN_FROM = {"sql": {"mysql", "postgresql", "oracle", "sql server", "mariadb"}, "html": {"react", "angular", "vue"}, "css": {"react", "angular", "vue"},
               "spring": {"spring boot"}, "oop": {"java", "c++", "c#"}, "javascript": {"typescript", "react"}}

WEIGHTS = {"required_skills": 0.45, "experience": 0.2, "location": 0.15, "preferred_skills": 0.1, "title": 0.1}


def norm_skill(s: str) -> str:
    s = re.sub(r"\s+", " ", s.lower().strip())
    return _ALIASES.get(s, s)


@dataclass
class MatchResult:
    score: float  # 0..100
    breakdown: dict[str, float]
    matched_required: list[str]
    missing_required: list[str]
    matched_preferred: list[str]
    missing_preferred: list[str]
    experience_fit: str
    location_fit: str
    reasons: list[str]
    confidence: float
    relevant_items: list[dict[str, Any]] = field(default_factory=list)
    hard_reject: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def _skill_hits(wanted: list[str], have: set[str]) -> tuple[list[str], list[str]]:
    have_n = {norm_skill(s) for s in have}
    have_n |= {k for k, sources in _KNOWN_FROM.items() if sources & have_n}
    hit, miss = [], []
    for s in wanted:  # "Java or Python" is met by either
        parts = [norm_skill(part) for part in [s, *s.split(" or ")]]
        if any(p in have_n for p in parts):
            hit.append(s)
        elif not all(p in _BASICS for p in parts):
            miss.append(s)
    return hit, miss


def match_job(job: JobAnalysis, *, skills: set[str], experience_years: float | None,
              preferences: dict[str, Any], items: list[dict[str, Any]] | None = None) -> MatchResult:
    reasons: list[str] = []
    breakdown: dict[str, float] = {}

    req_hit, req_miss = _skill_hits(job.required_skills, skills)
    pref_hit, pref_miss = _skill_hits(job.preferred_skills, skills)
    asked, liked = len(req_hit) + len(req_miss), len(pref_hit) + len(pref_miss)
    breakdown["required_skills"] = len(req_hit) / asked if asked else 0.5
    breakdown["preferred_skills"] = len(pref_hit) / liked if liked else 0.5
    if asked:
        reasons.append(f"Has {len(req_hit)} of {asked} required skills"
                       + (f"; missing {', '.join(req_miss)}" if req_miss else ""))
    else:
        reasons.append("The posting lists no required skills, so skill fit is uncertain")

    lo, hi = job.experience_min_years, job.experience_max_years
    if experience_years is None or (lo is None and hi is None):
        exp_fit, breakdown["experience"] = "unknown", 0.5
    elif lo is not None and experience_years < lo:
        gap = lo - experience_years
        exp_fit = f"short by {gap:.1f} years"
        breakdown["experience"] = max(0.0, 1 - gap / 2)  # a year short still has a chance
    elif hi is not None and experience_years > hi + 2:
        exp_fit, breakdown["experience"] = "over-qualified", 0.6
    else:
        exp_fit, breakdown["experience"] = "fits", 1.0
    reasons.append(f"Experience {exp_fit}" + (f" (asks {lo or 0:g}-{hi if hi is not None else '?'} years)" if lo or hi else ""))

    wanted_locs = [l.lower() for l in preferences.get("preferred_locations", [])]
    mode = preferences.get("work_mode")
    loc = job.location.lower()
    if job.work_mode == "remote" and (not mode or mode in ("remote", "any")):
        loc_fit, breakdown["location"] = "remote", 1.0
    elif not wanted_locs or not loc:
        loc_fit, breakdown["location"] = "unknown", 0.5
    elif any(mentions(loc, w) for w in wanted_locs):
        loc_fit, breakdown["location"] = "preferred city", 1.0
    else:
        loc_fit, breakdown["location"] = "outside preferred cities", 0.1
    reasons.append(f"Location: {loc_fit}")

    titles = [t.lower() for t in preferences.get("target_titles", [])]
    title_words = set(re.findall(r"[a-z]+", job.title.lower()))
    breakdown["title"] = 1.0 if any(set(t.split()) <= title_words for t in titles) else (0.5 if not titles else 0.2)

    hard = None
    avoid = [c.lower() for c in preferences.get("avoid_companies", [])]
    if job.company and job.company.lower() in avoid:
        hard = f"{job.company} is on your avoid list"
    if mode == "remote" and job.work_mode == "onsite":
        hard = hard or "Onsite role, you prefer remote"

    score = 100 * sum(WEIGHTS[k] * breakdown[k] for k in WEIGHTS)
    if hard:
        score = min(score, 10.0)
        reasons.insert(0, hard)
    if job.company and job.company.lower() in [c.lower() for c in preferences.get("preferred_companies", [])]:
        score = min(100.0, score + 5)
        reasons.append(f"{job.company} is a preferred company")

    known = sum(1 for k in ("required_skills", "experience", "location") if breakdown[k] != 0.5)
    confidence = round(0.4 + 0.2 * known, 2)

    relevant = []
    wanted = {norm_skill(p) for s in job.required_skills + job.preferred_skills for p in s.split(" or ")}
    for it in items or []:
        overlap = sorted(wanted & {norm_skill(s) for s in it.get("skills", [])})
        if overlap:
            relevant.append({"id": it.get("id"), "kind": it.get("kind"), "title": it.get("title"), "skills": overlap})
    relevant.sort(key=lambda x: len(x["skills"]), reverse=True)

    return MatchResult(round(score, 1), {k: round(v, 2) for k, v in breakdown.items()}, req_hit, req_miss, pref_hit,
                       pref_miss, exp_fit, loc_fit, reasons, confidence, relevant[:5], hard)


# ----------------------------------------------------------------------------- resumes


@dataclass
class ResumeChoice:
    document_id: int | None
    title: str
    version: int | None
    scores: list[dict[str, Any]]
    reason: str
    needs_user: bool


def select_resume(job: JobAnalysis, resumes: list[dict[str, Any]], *, preferred_title: str | None = None) -> ResumeChoice:
    """Pick by content coverage of the job's skills, never by file name.

    `resumes` rows need id, title, version and text (all chunks joined).
    Ties within 5 points go to the user unless a resume preference breaks them.
    """
    if not resumes:
        return ResumeChoice(None, "", None, [], "No resume uploaded", True)
    wanted_req = [norm_skill(p) for s in job.required_skills for p in s.split(" or ")]
    wanted_pref = [norm_skill(p) for s in job.preferred_skills for p in s.split(" or ")]
    scored = []
    for r in resumes:
        text = " " + re.sub(r"\s+", " ", r["text"].lower()) + " "
        has = lambda s: re.search(rf"(?<![a-z0-9]){re.escape(s)}(?![a-z0-9])", text) is not None  # noqa: E731
        req = sum(has(s) for s in wanted_req)
        pref = sum(has(s) for s in wanted_pref)
        score = 100 * (0.8 * (req / len(wanted_req) if wanted_req else 0) + 0.2 * (pref / len(wanted_pref) if wanted_pref else 0))
        scored.append({"document_id": r["id"], "title": r["title"], "version": r["version"], "score": round(score, 1),
                       "required_found": req, "preferred_found": pref})
    scored.sort(key=lambda x: x["score"], reverse=True)
    best = scored[0]
    tied = [s for s in scored if best["score"] - s["score"] < 5]
    if len(tied) > 1 and preferred_title:
        pick = next((s for s in tied if s["title"] == preferred_title), None)
        if pick:
            return ResumeChoice(pick["document_id"], pick["title"], pick["version"], scored,
                                f"Tied on content; your preferred resume is {pick['title']}", False)
    if len(tied) > 1:
        names = ", ".join(f"{s['title']} v{s['version']}" for s in tied)
        return ResumeChoice(None, "", None, scored, f"Resumes too close to call: {names}", True)
    return ResumeChoice(best["document_id"], best["title"], best["version"], scored,
                        f"Covers {best['required_found']} of {len(wanted_req)} required and "
                        f"{best['preferred_found']} of {len(wanted_pref)} preferred skills", False)
