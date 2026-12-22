from app.llm.tasks import JobAnalysis
from app.matching.engine import match_job, select_resume

JOB = JobAnalysis(title="Java Backend Engineer", company="Acme", location="Pune, India", work_mode="hybrid",
                  experience_min_years=2, experience_max_years=4,
                  required_skills=["Java", "Spring Boot", "PostgreSQL"], preferred_skills=["Kafka", "Kubernetes"])
PREFS = {"preferred_locations": ["Pune", "Bengaluru"], "target_titles": ["backend engineer"]}


def test_good_match_is_explained():
    m = match_job(JOB, skills={"java", "springboot", "postgres", "kafka"}, experience_years=2.4, preferences=PREFS)
    assert m.missing_required == [] and m.matched_preferred == ["Kafka"] and m.missing_preferred == ["Kubernetes"]
    assert m.experience_fit == "fits" and m.location_fit == "preferred city"
    assert m.score > 85 and m.reasons[0].startswith("Has 3 of 3 required")


def test_missing_required_skill_lowers_score_and_is_named():
    good = match_job(JOB, skills={"java", "spring boot", "postgresql"}, experience_years=3, preferences=PREFS)
    weak = match_job(JOB, skills={"java"}, experience_years=3, preferences=PREFS)
    assert weak.score < good.score - 25
    assert weak.missing_required == ["Spring Boot", "PostgreSQL"]


def test_skills_never_come_from_the_job_itself():
    m = match_job(JOB, skills=set(), experience_years=3, preferences=PREFS)
    assert m.matched_required == [] and m.breakdown["required_skills"] == 0


def test_hard_rejects():
    m = match_job(JOB, skills={"java"}, experience_years=3, preferences={**PREFS, "avoid_companies": ["acme"]})
    assert m.hard_reject and m.score <= 10
    onsite = JOB.model_copy(update={"work_mode": "onsite"})
    assert match_job(onsite, skills=set(), experience_years=3, preferences={"work_mode": "remote"}).hard_reject


def test_unknowns_lower_confidence():
    bare = JobAnalysis(title="Engineer")
    m = match_job(bare, skills={"java"}, experience_years=None, preferences={})
    assert m.confidence < 0.5 and m.experience_fit == "unknown"


def test_relevant_projects_listed():
    items = [{"id": 1, "kind": "project", "title": "Ledger", "skills": ["Kafka", "PostgreSQL"]},
             {"id": 2, "kind": "project", "title": "Portfolio", "skills": ["HTML"]}]
    m = match_job(JOB, skills={"java"}, experience_years=3, preferences=PREFS, items=items)
    assert [r["title"] for r in m.relevant_items] == ["Ledger"]


def test_resume_chosen_by_content_not_name():
    resumes = [
        {"id": 1, "title": "Java Backend Resume FINAL", "version": 1, "text": "React, Redux, CSS, Figma"},
        {"id": 2, "title": "resume2", "version": 3, "text": "Java, Spring Boot, PostgreSQL, Kafka services"},
    ]
    c = select_resume(JOB, resumes)
    assert c.document_id == 2 and not c.needs_user


def test_near_tie_goes_to_user_unless_preference():
    resumes = [{"id": 1, "title": "A", "version": 1, "text": "Java Spring Boot PostgreSQL"},
               {"id": 2, "title": "B", "version": 1, "text": "Java Spring Boot PostgreSQL"}]
    assert select_resume(JOB, resumes).needs_user
    assert select_resume(JOB, resumes, preferred_title="B").document_id == 2


def test_no_resume():
    assert select_resume(JOB, []).needs_user
