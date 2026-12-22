"""Deterministic check that a generated answer is supported by its sources.

A small model can cite a source and still add a detail that isn't in it. So
we check, without the model:

1. Every claim cites at least one provided source id.
2. Every sentence of the answer appears in some claim.
3. Every number, year and percentage in a claim occurs in its cited sources
   as a whole token ("5" is not supported by "2015").
4. Every capitalised term or known technology in a claim occurs in its cited
   sources or in the question (company names, products, skills).
5. Every other content word is supported by the cited sources or the
   question, apart from a short list of neutral authoring verbs ("built",
   "worked"). "Led a large team" needs a source that says so.

The check is deliberately strict: a false rejection costs one question to the
user; a false acceptance puts an invented fact on an application.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.rag.store import Evidence

_TECH = {
    "java", "python", "kotlin", "scala", "go", "golang", "rust", "c++", "c#", ".net", "javascript", "typescript",
    "react", "angular", "vue", "node", "node.js", "spring", "spring boot", "hibernate", "kafka", "rabbitmq",
    "redis", "postgresql", "postgres", "mysql", "mongodb", "cassandra", "elasticsearch", "docker", "kubernetes",
    "aws", "azure", "gcp", "terraform", "jenkins", "graphql", "grpc", "microservices", "django", "flask",
    "fastapi", "pandas", "spark", "hadoop", "airflow", "linux", "git", "jira", "selenium", "playwright",
}
_STOP_CAPS = {"I", "My", "The", "A", "An", "In", "At", "On", "As", "This", "That", "We", "Our", "It", "For", "With",
              "And", "Also", "During", "While", "Currently", "Yes", "No"}
_NUMBER = re.compile(r"\b\d+(?:[.,]\d+)?(?:%|[kKmMbBxX]\b|\+)?")
_WORD = re.compile(r"[a-z][a-z0-9+#]*")
# Function words, and neutral verbs that describe doing the work the source
# names without adding a claim of their own. Leadership, scale and outcome
# words ("led", "large", "cut", "half") are deliberately absent.
_NEUTRAL = {
    "a", "an", "the", "and", "or", "but", "of", "in", "on", "at", "to", "for", "with", "by", "from", "as", "into",
    "onto", "over", "under", "about", "via", "using", "use", "used", "uses", "is", "are", "was", "were", "be", "been",
    "being", "have", "has", "had", "do", "does", "did", "i", "me", "my", "we", "our", "us", "it", "its", "this",
    "that", "these", "those", "there", "which", "who", "whom", "what", "when", "where", "how", "also", "both", "each",
    "while", "during", "then", "so", "such", "can", "could", "will", "would", "am", "not", "no", "yes", "if", "than",
    "built", "build", "building", "developed", "develop", "developing", "created", "create", "creating",
    "implemented", "implement", "implementing", "designed", "design", "designing", "wrote", "written", "write",
    "writing", "worked", "work", "working", "works", "experience", "experienced", "involving", "involved",
    "including", "include", "includes", "project", "projects", "part", "role", "where", "currently", "since",
}


def _stem(word: str) -> str:
    for suffix, repl in (("ies", "y"), ("ments", ""), ("ment", ""), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: len(word) - len(suffix)] + repl
    return word
_CAPS = re.compile(r"\b[A-Z][A-Za-z0-9+#.]*(?:\s+[A-Z][A-Za-z0-9+#.]*)*")


@dataclass
class GroundingReport:
    ok: bool
    problems: list[str] = field(default_factory=list)


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower())


def check_grounding(answer: str, claims: list[dict], sources: dict[int, Evidence], *, question: str = "") -> GroundingReport:
    problems: list[str] = []
    if not claims:
        return GroundingReport(False, ["answer has no claims with citations"])

    claim_texts = [_norm(c["text"]) for c in claims]
    for sentence in _sentences(answer):
        s = _norm(sentence).rstrip(".!?")
        if not any(s in c or c.rstrip(".!?") in s for c in claim_texts):
            problems.append(f"sentence not backed by a cited claim: {sentence[:120]!r}")

    q = _norm(question)
    for claim in claims:
        ids = [i for i in claim.get("evidence_ids", []) if i in sources]
        if not ids:
            problems.append(f"claim cites no provided source: {claim['text'][:120]!r}")
            continue
        support = _norm(" ".join(sources[i].text + " " + sources[i].section for i in ids))
        text = claim["text"]
        support_numbers = {n.lower() for n in _NUMBER.findall(support)}
        for num in _NUMBER.findall(text):
            if num.lower() not in support_numbers:
                problems.append(f"number {num!r} not in cited sources")
        known = {_stem(w) for w in _WORD.findall(support + " " + q)}
        for word in _WORD.findall(_norm(text)):
            if word in _NEUTRAL or word.isdigit() or _stem(word) in known:
                continue
            problems.append(f"word {word!r} not supported by cited sources")
        for phrase in _CAPS.findall(text):
            for word in phrase.split():
                if word in _STOP_CAPS or len(word) < 2:
                    continue
                if word.lower() not in support and word.lower() not in q:
                    problems.append(f"term {word!r} not in cited sources")
        lowered = _norm(text)
        for tech in _TECH:
            if re.search(rf"(?<![a-z0-9]){re.escape(tech)}(?![a-z0-9])", lowered) and tech not in support and tech not in q:
                problems.append(f"technology {tech!r} not in cited sources")
    # de-duplicate while keeping order
    seen: set[str] = set()
    problems = [p for p in problems if not (p in seen or seen.add(p))]
    return GroundingReport(not problems, problems)
