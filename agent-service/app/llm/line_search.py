"""Pick the resume lines that answer a question, or fit a job, without the big model.

On the user's laptop qwen3:4b takes about 10 seconds to pick two lines (12 of 14 test questions right);
two small chat models took 2 to 3 seconds and got 3 and 4 right. The 46 MB search model compares a
question with every line in 0.03 seconds, and shared technologies and words settle what it can't.
When the best line isn't clearly good, ``sure`` is False and the caller asks the big model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.discovery.facts import skills_in
from app.rag.embed import Embedder, cosine

# How interview questions ask, taken off so that only the topic is compared.
_ASKING = re.compile(
    r"^(?:please |briefly |can you |could you |kindly )*(?:tell (?:us|me)(?: more)? about|describe|explain|share|walk (?:us|me) through|"
    r"give (?:us )?an example of|summari[sz]e|what (?:is|are|was|have|has|did|do)|which|how (?:have|did|do|would|much))\s*"
    r"(?:your |you |some |any |the )*(?:most |best |biggest )?(?:experience |work |knowledge |expertise |background )*(?:of |with |in |on |using |done with |done )?"
    r"(?:a |an |the )?(?:time |situation |project |example |moment )*(?:when |where |in which |that )?(?:you(?:'ve| have)? )?", re.I)
# What people say in a question, and what a resume says about the same thing.
_TOPICS = (
    (r"performan|speed|faster|optimi|scal|latency|efficien", "improved efficiency latency performance optimised search indexing memory"),
    (r"ci ?/ ?cd|deploy|releas|pipeline|devops", "build and deployment pipelines Jenkins application releases"),
    (r"secur|vulnerab", "security scans findings vulnerabilities permission checks"),
    (r"\bbugs?\b|debug|defect|troubleshoot|incident|outage|production issue|root cause", "investigated defects errors logs root cause resolved issues"),
    (r"\btest", "unit tests testing validated"),
    (r"databas|\bsql\b|schema|quer(?:y|ies)", "database table indexing MySQL queries"),
    (r"\bai\b|\bllms?\b|genai|generative|machine learning|\bagents?\b", "LLM language models agent local AI"),
    (r"cloud|serverless", "AWS Lambda S3 API Gateway serverless"),
    (r"migrat|upgrad|legacy|moderni", "migrating versions compatibility upgrade"),
    (r"front ?-?end|user interface|\bui\b", "React frontend dashboard workflows"),
    (r"proud|achievement|accomplish|from scratch|start to finish|end[ -]to[ -]end|ownership|built from", "designed and developed a full platform end-to-end functionality"),
    (r"automat", "automation Playwright workflows"),
)
_STOP = frozenset("a an the and or of in on at to for with by from as is are was were be been have has had do does did you your we our us me my i it its this that "
                  "these those what which who when where why how tell about describe explain share experience work worked working project projects time "
                  "something anything someone role job company team using used use built build made make did done any some".split())
_VAGUE = re.compile(r"^(?:Worked on|Contributed to|Helped|Assisted|Involved)\b")
LINES, CLOSE = 2, 0.07
_vectors: dict[tuple[str, str], list[float]] = {}


@dataclass(frozen=True)
class Picked:
    lines: list[dict[str, Any]]
    sure: bool
    best: float = 0.0


def _stems(text: str) -> set[str]:
    return {w[:6] for w in re.findall(r"[a-z][a-z+#]{3,}", text.lower()) if w not in _STOP}


def topic_of(question: str) -> str:
    topic = _ASKING.sub("", question.strip()).strip(" ?.!") or question
    more = " ".join(words for rx, words in _TOPICS if re.search(rx, question, re.I))
    return f"{topic}. {more}".strip(". ") if more else topic


def vectors_of(embedder: Embedder, texts: list[str]) -> list[list[float]]:
    new = [t for t in dict.fromkeys(texts) if (embedder.model, t) not in _vectors]
    if new:
        if len(_vectors) > 2000:
            _vectors.clear()
        for t, v in zip(new, embedder.embed(new)):
            _vectors[(embedder.model, t)] = v
    return [_vectors[(embedder.model, t)] for t in texts]


def order_for_job(embedder: Embedder, texts: list[str], target: str) -> list[int]:
    """The lines' positions, the ones that say most about this job first. Equal ones keep their place."""
    if len(texts) < 2:
        return list(range(len(texts)))
    of_target, *vectors = vectors_of(embedder, [target, *texts])
    want, words = set(skills_in(target)), _stems(target)

    def worth(i: int) -> float:
        shared = len(want & set(skills_in(texts[i])))
        return round(cosine(of_target, vectors[i]) + 0.11 * min(shared, 4) + 0.05 * min(len(words & _stems(texts[i])), 3)
                     - (0.07 if _VAGUE.match(texts[i]) else 0), 2)

    return sorted(range(len(texts)), key=lambda i: (-worth(i), i))


def pick_by_search(embedder: Embedder, lines: list[dict[str, Any]], target: str, *, question: bool) -> Picked:
    """``target`` is the question, or for a job its title and the skills it asks for."""
    if not lines:
        return Picked([], True)
    asked = topic_of(target) if question else target
    of_target, *vectors = vectors_of(embedder, [asked, *(x["text"] for x in lines)])
    want, words = set(skills_in(target)), _stems(asked)
    scored = []
    for i, (line, v) in enumerate(zip(lines, vectors)):
        text = line["text"]
        shared = len(want & set(skills_in(text)))
        overlap = len(words & _stems(text))
        closeness = cosine(of_target, v)
        score = closeness + 0.11 * min(shared, 3 if question else 4) + 0.05 * min(overlap, 3) - (0.07 if _VAGUE.match(text) else 0)
        if not question and "experience" in str(line.get("section", "")).lower():
            score += 0.04  # paid work before own projects, when a job asks why
        scored.append((score, -i, closeness, shared + overlap))
    order = sorted(range(len(lines)), key=lambda i: scored[i], reverse=True)
    best, _, closeness, common = scored[order[0]]
    if closeness < 0.2 and not common:
        return Picked([], True, round(best, 3))
    picked = [lines[order[0]]]
    for i in order[1:LINES]:
        if scored[i][0] >= best - (CLOSE if question else 0.15) and scored[i][3]:
            picked.append(lines[i])
    return Picked(picked, sure=best >= 0.42 and (common > 0 or closeness >= 0.4), best=round(best, 3))
