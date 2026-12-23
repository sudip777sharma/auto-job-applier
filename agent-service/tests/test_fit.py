"""Which found jobs come first (app/discovery/fit.py). Titles are like the real ones seen on 24 December 2026."""

import pytest

from app.discovery import fit
from app.llm.tasks import JobAnalysis
from app.matching.engine import match_job

SKILLS = {"java", "spring boot", "microservices", "rest apis", "mysql", "react", "javascript", "python", "node.js", "aws", "ci/cd"}
ITEMS = [{"kind": "experience", "is_current": True, "description": "- Built REST APIs with Java and Spring Boot\n- Moved five services to a newer Java version",
          "skills": ["Java", "Python"]}, {"kind": "project", "description": "Python agent\nPython tools\nPython tests", "skills": ["Python"]}]


def score(title, required, low=None, high=None):
    facts = JobAnalysis(title=title, required_skills=required, experience_min_years=low, experience_max_years=high, location="Pune, India")
    m = match_job(facts, skills=SKILLS, experience_years=2.3, preferences={"preferred_locations": ["Pune"]}, items=ITEMS)
    return fit.adjust(m.score, facts, title, skills=SKILLS, main=fit.main_language(ITEMS), years=2.3)


def test_the_main_language_is_the_one_of_the_paid_work():
    assert fit.main_language(ITEMS) == "java"
    assert fit.main_language([{"kind": "project", "description": "Python", "skills": ["Python"]}]) is None


def test_the_users_own_work_comes_first():
    java = score("SDE I", ["OOP", "REST APIs", "Java or TypeScript or Python", "Data Structures"])
    others = {
        "Salesforce Developer": score("Salesforce Developer", ["JavaScript", "REST APIs", "CI/CD"]),
        "NetSuite Developer": score("NetSuite Developer", ["JavaScript", "Node.js", "REST APIs"], 3),
        "Python": score("Software Engineer (Backend)", ["Python", "REST APIs", "Django"], 2),
        "C": score("Sr. Software Development Engineer (Backend Dev - C)", ["Data Structures", "Git"], 3),
        "DevOps": score("Platform Engineer III", ["Python or Go or Ruby", "Docker", "AWS", "CI/CD", "Terraform"], 3, 6),
    }
    assert all(java > s + 10 for s in others.values()), (java, others)


@pytest.mark.parametrize(("title", "better"), [("Associate Software Engineer", True), ("Software Engineer 2", True), ("Software Engineer", False)])
def test_a_title_says_the_level_when_the_posting_gives_no_years(title, better):
    assert (score(title, ["Java"]) > score("Software Engineer", ["Java"])) is better


def test_basics_are_never_called_missing():
    facts = JobAnalysis(title="x", required_skills=["OOP", "Algorithms", "Agile", "SQL", "HTML", "Kafka"])
    m = match_job(facts, skills=SKILLS, experience_years=2, preferences={})
    assert m.missing_required == ["Kafka"] and "SQL" in m.matched_required and "HTML" in m.matched_required
