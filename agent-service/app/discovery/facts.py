"""Read a job description with rules: skills, years, work mode. No model, a few milliseconds.

qwen3:4b needed 22 to 90 seconds for the same facts on the user's laptop. The rules read what job pages
write in the same few ways; the model is asked only when they don't find enough (``enough``).
"""

from __future__ import annotations

import re
import zlib
from pathlib import Path

from app.llm.tasks import JobAnalysis
from app.matching.places import is_place

RULES = f"{zlib.crc32(Path(__file__).read_bytes().replace(bytes([13]), b'')):08x}"  # what was read with other rules is read again

# Name as shown -> how pages write it (regular expressions, matched as whole words, case ignored
# unless the pattern says otherwise). "Go" and "R" are only skills when written like a language name.
TECH: dict[str, str] = {
    "Java": r"java(?!\s*script)(?:\s*\d+)?|core java|j2ee|java ee", "Kotlin": "kotlin", "Scala": "scala", "Python": r"python(?:\s*3)?",
    "Go": r"golang|(?-i:Go)(?=\s*(?:,|/|or\b|and\b|\)|\.|;|$|lang|programming|services|developer|engineer))", "Rust": r"(?-i:Rust)",
    "C++": r"c\+\+(?:\d+)?", "C#": r"c#", ".NET": r"\.net(?:\s*core)?|asp\.net", "PHP": "php", "Ruby": r"ruby(?: on rails)?|rails",
    "Perl": "perl", "Swift": r"(?-i:Swift)", "Objective-C": r"objective-?c", "JavaScript": r"javascript|es6", "TypeScript": "typescript",
    "React": r"react(?:\.?js)?(?!\s*native)", "React Native": r"react[ -]native", "Angular": r"angular(?:\.?js)?", "Vue": r"vue(?:\.?js)?",
    "Next.js": r"next\.?js", "Node.js": r"node(?:\.?js)", "Express": r"express\.?js", "HTML": r"html5?", "CSS": r"css3?|sass|scss",
    "Spring Boot": r"spring[ -]?boot", "Spring": r"spring(?![ -]?boot)(?:\s+(?:framework|mvc|cloud|security|data(?: jpa)?|batch))?",
    "Hibernate": r"hibernate|jpa", "Maven": "maven", "Gradle": "gradle", "JUnit": r"junit|mockito", "Quarkus": "quarkus",
    "Micronaut": "micronaut", "Django": "django", "Flask": "flask", "FastAPI": r"fast ?api", "GraphQL": "graphql", "gRPC": "grpc",
    "REST APIs": r"rest(?:ful)?(?:[ -](?:api|service|web service|endpoint|interface)s?)|restful|rest api design|(?-i:REST)",
    "Microservices": r"micro-?services?(?: architecture)?", "Kafka": r"(?:apache )?kafka", "RabbitMQ": "rabbitmq", "ActiveMQ": "activemq",
    "SQL": r"sql(?! server)", "MySQL": "mysql", "PostgreSQL": r"postgres(?:ql)?", "Oracle": r"oracle(?: db| database)?", "SQL Server": r"sql server|mssql",
    "MongoDB": r"mongo(?:db)?", "Cassandra": "cassandra", "DynamoDB": "dynamo ?db", "Redis": "redis", "Elasticsearch": r"elastic ?search|opensearch",
    "Neo4j": "neo4j", "Snowflake": "snowflake", "BigQuery": "big ?query", "Redshift": "redshift", "Spark": r"(?:apache |py)?spark",
    "Flink": "flink", "Hadoop": "hadoop", "Airflow": "airflow", "Databricks": "databricks", "dbt": r"(?-i:dbt)",
    "AWS": r"aws|amazon web services", "Azure": "azure", "GCP": r"gcp|google cloud(?: platform)?", "Docker": r"docker|containeri[sz]ation",
    "Kubernetes": r"kubernetes|k8s|eks|gke|aks", "Terraform": "terraform", "Ansible": "ansible", "Helm": r"(?-i:Helm)", "Jenkins": "jenkins",
    "CI/CD": r"ci ?/ ?cd|continuous (?:integration|delivery|deployment)", "Git": r"git(?!hub actions)(?:hub|lab)?", "Linux": r"linux|unix",
    "Prometheus": "prometheus", "Grafana": "grafana", "Datadog": "datadog", "Splunk": "splunk", "Selenium": "selenium", "Playwright": "playwright",
    "Cypress": r"(?-i:Cypress)", "Machine Learning": r"machine learning", "Deep Learning": "deep learning", "PyTorch": "pytorch", "TensorFlow": "tensorflow",
    "LLMs": r"llms?|large language models?|generative ai|gen ?ai", "RAG": r"(?-i:RAG)|retrieval[ -]augmented", "LangChain": r"lang(?:chain|graph)",
    "NLP": r"nlp|natural language processing", "Pandas": r"pandas|numpy", "Tableau": "tableau", "Power BI": "power ?bi",
    "Data Structures": r"data structures?(?: and algorithms| & algorithms)?|\bdsa\b", "Algorithms": "algorithms?",
    "System Design": r"system design|distributed systems?", "Concurrency": r"concurrency|multi-?threading", "OOP": r"oops?\b|object[ -]oriented(?: programming| design)?",
    "Design Patterns": "design patterns?", "Agile": r"agile|scrum", "Salesforce": "salesforce", "SAP": r"(?-i:SAP)", "ServiceNow": "servicenow",
    "Android": "android", "iOS": r"(?-i:iOS)", "Flutter": "flutter", "Snowpark": "snowpark", "Vert.x": r"vert\.?x", "Thrift": "thrift", "WebSockets": "web ?sockets?",
}
_TECH = [(name, re.compile(rf"(?<![\w.+#])(?:{pattern})(?![\w+#])", re.I)) for name, pattern in TECH.items()]

_PREFERRED = re.compile(r"nice[ -]to[ -]haves?|good[ -]to[ -]haves?|preferred|bonus|brownie|desirable|desired|a plus\b|plus points|extra credit|"
                        r"would be (?:a )?(?:great|nice|plus|helpful|bonus|advantage)|added advantage|ideally|stand out|not required|optional", re.I)
_REQUIRED = re.compile(r"\b(?:requirements?|qualifications?|must[ -]haves?|what (?:you|we)(?:'|’)?(?:ll|re)? ?(?:will )?(?:need|bring|have|look|looking|expect)|"
                       r"who you are|about you|you have|your (?:profile|background|skills)|skills?(?: and experience| required| & experience)?|"
                       r"experience|minimum|basic|eligibility|key skills|technical skills|we(?:'|’)?re looking for|you(?:'|’)?ll (?:need|bring))\b", re.I)
_DUTIES = re.compile(r"\b(?:responsibilit|what you(?:'|’)?(?:ll| will)? (?:be )?do|the role|your role|role overview|job description|day[ -]to[ -]day|"
                     r"in this role|key duties|you will|about the (?:job|role)|impact)\b", re.I)
_IGNORED = re.compile(r"\b(?:benefits?|perks|what we offer|we offer|about (?:us|the company|the team|our)|who we are|our (?:values|culture|story)|how we hire|"
                      r"interview process|equal opportunit|compensation|salary|why (?:join|work)|life at|privacy|apply for this|other openings?)\b", re.I)
_YEARS_RANGE = re.compile(r"(\d{1,2})\s*\+?\s*(?:years?|yrs?)?\s*(?:-|–|—|to)\s*(\d{1,2})\s*\+?\s*(?:years?|yrs?)", re.I)
_YEARS_MIN = re.compile(r"(\d{1,2})\s*\+?\s*(?:or more |plus )?(?:years?|yrs?)", re.I)
_YEARS_MAX = re.compile(r"(?:up to|less than|under|maximum(?: of)?|max)\s*(\d{1,2})\s*(?:years?|yrs?)", re.I)
_WORK = (("hybrid", r"\bhybrid\b"), ("remote", r"\b(?:fully |100% )?remote(?:ly)?\b|work from (?:home|anywhere)"),
         ("onsite", r"\bon-?site\b|\bin[ -]office\b|work from (?:the )?office"))
_NOT_REMOTE = re.compile(r"\b(?:not|no|isn't|non-?)\s*(?:a )?remote\b", re.I)


def skills_in(text: str) -> list[str]:
    """The technologies a text names, in the order it names them."""
    found = [(m.start(), name) for name, rx in _TECH if (m := rx.search(text))]
    return [name for _, name in sorted(found)]


def _alternatives(sentence: str, names: list[str]) -> list[str]:
    """"Java, Python or Go" asks for one of three: one entry "Java or Python or Go", not three to miss."""
    if len(names) < 2 or len(names) > 5 or not re.search(r"\bor\b|/", sentence, re.I):
        return names
    if re.search(r"\b(?:one or more|any|one|either|at least one) of\b", sentence, re.I) and len(" or ".join(names)) <= 40:
        return [" or ".join(names)]
    spans = sorted((m.start(), m.end(), n) for n, rx in _TECH if n in names and (m := rx.search(sentence)))
    out: list[list[str]] = [[spans[0][2]]]
    for (_, end, _), (start, _, name) in zip(spans, spans[1:]):
        gap = sentence[end:start].strip().lower()
        if re.fullmatch(r"(?:,)?\s*or(?: in| with)?|/|,?\s*or similar", gap) or (gap == "," and re.search(
                r"^[\s\w+#./,-]{0,40}?\bor\b", sentence[start:], re.I) and not re.search(r"\band\b", sentence[start:start + 40], re.I)):
            out[-1].append(name)
        else:
            out.append([name])
    joined = [" or ".join(g) for g in out]
    return [j if len(j) <= 40 else g[0] for j, g in zip(joined, out)]


def job_facts(text: str, *, title: str = "", company: str = "", location: str = "") -> JobAnalysis:
    required: list[str] = []
    preferred: list[str] = []
    mentioned: list[str] = []
    years: list[tuple[int, int | None]] = []
    mode = "duties"
    for raw in re.split(r"[\n\r]+|(?<=[.;!?])\s+(?=[A-Z0-9•])", text):
        line = re.sub(r"\s+", " ", raw).strip(" \t-•*·●▪◦–")
        if not line:
            continue
        heading = len(line) <= 70 and (line.endswith(":") or len(line.split()) <= 7) and not line.endswith((".", ","))
        if heading:
            if _PREFERRED.search(line):
                mode = "preferred"
            elif _IGNORED.search(line):
                mode = "ignored"
            elif _REQUIRED.search(line):  # before duties: "What you will need" also says "you will"
                mode = "required"
            elif _DUTIES.search(line):
                mode = "duties"
        if mode == "ignored" and not (heading and skills_in(line)):
            continue
        soft = mode == "preferred" or bool(_PREFERRED.search(line)) and not heading
        # "Required: Java, Spring Boot" on one line is a requirement wherever it stands.
        hard = not soft and (mode == "required" or bool(re.search(r"\b(?:required|must|strong|proficien|expert|hands[ -]on|experience (?:with|in|building))",
                                                                   line, re.I)))
        names = _alternatives(line, skills_in(line))
        (preferred if soft else required if hard else mentioned).extend(names)
        if not soft and re.search(r"experience|exp\b|years", line, re.I):
            if m := _YEARS_RANGE.search(line):
                years.append((int(m[1]), int(m[2])))
            elif m := _YEARS_MAX.search(line):
                years.append((0, int(m[1])))
            elif (m := _YEARS_MIN.search(line)) and re.search(r"experience|exp\b|working|building|developing|in software", line, re.I):
                years.append((int(m[1]), None))
    if len(required) < 2:  # a page that lists no requirements still says what the work is done with
        required += mentioned
    required = list(dict.fromkeys(required))
    single = {p for r in required for p in r.split(" or ")}
    preferred = [p for p in dict.fromkeys(preferred) if p not in single and p not in required]
    years = [(lo, hi) for lo, hi in years if lo <= 20 and (hi is None or lo <= hi <= 30)]
    low, high = max(years, key=lambda y: y[0]) if years else (None, None)
    where = f"{title}\n{location}\n{text}"
    work = next((name for name, rx in _WORK if re.search(rx, _NOT_REMOTE.sub(" ", where), re.I)), "unknown")
    kind = "internship" if re.search(r"\bintern(?:ship)?\b", title, re.I) else \
        "contract" if re.search(r"\b(?:contract(?:or)?|c2h|contract[ -]to[ -]hire)\b", title, re.I) else \
        "full_time" if re.search(r"\bfull[ -]?time\b", text, re.I) else "unknown"
    return JobAnalysis(title=title, company=company, location=location, employment_type=kind, work_mode=work,
                       experience_min_years=low, experience_max_years=high, required_skills=required, preferred_skills=preferred)


def enough(facts: JobAnalysis) -> bool:
    """Can the job be scored from this, or should the model read the page?"""
    return bool(facts.title and facts.company and facts.company.lower() != "unknown" and len(facts.required_skills) >= 2)


_SITE_WORDS = re.compile(r"\b(?:careers?|jobs?|job board|openings?|hiring|join us|apply(?: now| online)?|application|linkedin|greenhouse|lever|"
                         r"ashby|workable|smartrecruiters|home|official site)\b", re.I)


def company_from(page_title: str, heading: str) -> str:
    """The company a page's title names beside the job: "Job Application for Engineer at Acme" -> "Acme"."""
    text = re.sub(r"\s+", " ", page_title or "").strip()
    text = re.sub(r"^job application for ", "", text, flags=re.I)
    if heading and heading.lower() in text.lower():
        i = text.lower().index(heading.lower())
        before, after = text[:i], text[i + len(heading):]
    else:
        parts = re.split(r"\s+(?:at|@)\s+", text)
        before, after = "", parts[-1] if len(parts) == 2 else ""
    for side in (after, before):
        side = re.sub(r"^\s*(?:at|@|with)\s+", "", side.strip(" -\u2013\u2014|:,\u00b7"), flags=re.I)
        for part in re.split(r"\s+[|\u2013\u2014\u00b7-]\s+", side):
            name = re.sub(r"\s+", " ", _SITE_WORDS.sub(" ", part)).strip(" -|:,.")
            if 2 <= len(name) <= 60 and re.search(r"[A-Za-z]", name) and not skills_in(name) and not is_place(name):
                return name
    return ""
