"""What the app works out by itself instead of asking: years from the resume's dates, the right city of a list, and more.

From the night of 24 December 2026, when Capco's form asked the user twelve questions and he said seven of them should
have been known."""

import re
from datetime import date

import pytest

from app.autopilot.memory import memory_for, remember
from app.browser.snapshot import FormField
from app.forms.planner import JobContext, Outcome, build_plan
from app.forms.topics import Ask, subject
from app.profile.models import CandidateFact, CandidateProfile, FactKey, FactStatus, with_scheme
from app.profile.store import ProfileItem, save_item
from app.profile.years import years_answer
from app.storage.repository import load_profile

TODAY = date(2026, 12, 24)
WORK = [
    {"kind": "experience", "title": "Engineer", "organization": "Initech", "start_date": "2024-08-01", "is_current": True,
     "description": "- Developed RESTful APIs using Java, Spring Boot and MySQL across microservices.\n- Built a React dashboard on AWS Lambda.", "skills": ["Java", "Spring Boot", "MySQL"]},
    {"kind": "project", "title": "Interviewer", "start_date": "2023-08-01", "end_date": "2024-07-31", "description": "- Full-stack platform: React in front, Node.js and Flask behind.", "skills": ["React", "Node.js", "Flask"]},
    {"kind": "project", "title": "An agent", "description": "Python and LLMs", "skills": ["Python"]},
]


def years(question, options=(), total=3.4, **k):
    got = years_answer(WORK, question, options, total=total, today=TODAY, **k)
    return got[0] if got else None


@pytest.mark.parametrize("question, options, expected", [
    ("How many years of experience as Full stack developer?", (), "3.4"),
    ("How many years of experience you have in Java development?", (), "2.4"),
    ("How many years of experience you have in Micro-services/ Spring Boot?", ("0-3yrs", "3yrs+"), "0-3yrs"),
    ("How many years of experience you have in front end development?", ("0-1yr", "1-2yrs", "2yrs+"), "2yrs+"),
    ("How many years of professional experience do you have with React?", (), "2.4"),          # the project isn't paid work
    ("Do you have 2+ years of experience in Java?", ("Yes", "No"), "Yes"),
    ("Do you have at least 5 years of experience with Java?", ("Yes", "No"), None),            # a No is only the user's to say
    ("How many years of Kafka experience do you have?", (), None),                             # not in any dated entry
    ("Years of experience in Python", (), None),                                               # only in a project without dates
    ("How many years of experience do you have leading teams?", (), None),
    ("Total years of experience", (), None),                                                   # a saved fact, not this
    ("How many years of relevant experience do you have?", (), None),
    ("Rate your Java experience", ("Basic", "Advanced"), None),
    ("Do you have experience in Java?", ("Yes", "No"), None),
])
def test_years_come_from_the_dates_in_the_resume(question, options, expected):
    assert years(question, options) == expected


def test_years_never_go_over_what_the_user_says_in_total_and_overlaps_count_once():
    assert years("How many years of React experience do you have?", total=3) == "3"
    assert years("How many years of React experience do you have?", total=2.4) == "2.4", "a total without the project leaves it out"
    twice = [*WORK, {**WORK[0], "organization": "Umbrella", "start_date": "2025-01-01", "end_date": "2025-12-31", "is_current": False}]
    assert years_answer(twice, "Years of Java experience", total=None, today=TODAY)[0] == "2.4"
    assert years("How many years of Java experience?", whole=True) == "2", "a number box takes whole years"
    assert "Initech since August 2024" in years_answer(WORK, "Years of Java experience", total=3.4, today=TODAY)[1]


def test_questions_the_first_real_forms_asked_again():
    assert subject("What is your Current CTC (Fixed and Var)?") is FactKey.CURRENT_CTC
    assert subject("What is your current fixed CTC?") is None, "only a part of it is another question"
    for q in ("Are you currently working?", "Are you currently employed?", "Currently working?"):
        assert subject(q) is Ask.EMPLOYED, q
    for q in ("Are you currently working at Acme?", "Are you currently working in Java?", "Are you currently employed by a competitor?"):
        assert subject(q, company="Acme") is not Ask.EMPLOYED, q


@pytest.mark.parametrize("typed, kept", [("sudip777", "https://www.linkedin.com/in/sudip777"), ("www.linkedin.com/in/x-y", "https://www.linkedin.com/in/x-y"),
                                         ("https://www.linkedin.com/in/x", "https://www.linkedin.com/in/x"), ("my linkedin", "my linkedin"), ("-", "-")])
def test_a_bare_linkedin_name_becomes_its_address(typed, kept):
    assert with_scheme(FactKey.LINKEDIN_URL, typed) == kept


def _profile(**facts):
    return CandidateProfile.from_facts([CandidateFact(key=FactKey(k), value=v, status=FactStatus.VERIFIED, source="user:synthetic") for k, v in facts.items()])


def _field(label, role="combobox", options=()):
    return FormField("e1", role, label, None, None, None, False, True, False, options=options)


CITIES = ["Bangalore", "Pune", "Hyderabad"]


@pytest.mark.parametrize("place, offered, picked", [
    ("India - Pune", ("Bengaluru", "Pune", "Gurugram"), "Pune"),       # the job is there
    ("Bengaluru, India", ("Hyderabad", "Bengaluru", "Other"), "Bengaluru"),
    ("India", ("Pune", "Hyderabad"), "Pune"),                          # the user's own order
    ("India - Chennai", ("Chennai", "Mumbai"), None),
])
def test_one_city_of_the_user_s_list_goes_into_a_list_that_takes_one(place, offered, picked):
    me, job = _profile(preferred_locations=CITIES), JobContext(company="Acme", place=place)
    known = build_plan([_field("What is your preferred location?", options=offered)], me, None, job).decisions[0]
    assert (known.action.value if known.action else None) == picked
    # The same list before it was opened: one city is typed if it has to be searched, and all of them may be chosen from it.
    unread = build_plan([_field("What is your preferred location?")], me, None, job).decisions[0]
    assert "," not in unread.action.value and unread.action.choose(offered) == picked


def test_a_city_given_for_one_form_does_not_replace_the_list(pg):
    from app.storage.repository import save_fact

    save_fact(pg, CandidateFact(key=FactKey.PREFERRED_LOCATIONS, value=CITIES, status=FactStatus.VERIFIED, source="user:synthetic"))
    q = {"ref": "e1", "label": "Location Preference", "role": "combobox", "options": ["Bengaluru", "Other"], "outcome": "verification_failed", "saved": "Bangalore, Pune, Hyderabad"}
    assert memory_for(q).kind == "answer"
    remember(pg, [q], {"e1": "Bengaluru"}, {"e1"}, "Acme")
    assert load_profile(pg).get(FactKey.PREFERRED_LOCATIONS).value == CITIES


async def test_the_form_gets_the_years_and_the_review_says_where_from(pg, tmp_path):
    from tests.test_remembering import FIRST, form, run

    for key, value in (("full_name", "Asha Rao"), ("total_experience_years", 3.4), ("current_company", "Initech"), ("preferred_locations", CITIES), ("current_ctc", "7 LPA")):
        repo_save(pg, key, value)
    for item in WORK:
        save_item(pg, ProfileItem(**item, status=FactStatus.VERIFIED, source="user:synthetic"))
    page = form(FIRST, ("How many years of experience as Full stack developer?", ()), ("How many years of experience you have in Micro-services/ Spring Boot?", ("0-3yrs", "3yrs+")),
                ("Are you currently working?", ("Yes", "No")), ("What is your Current CTC (Fixed and Var)?", ()), ("What is your preferred location?", ("Hyderabad", "Bengaluru", "Pune")))
    _, _, review = await run(pg, tmp_path, page, "Acme", "y1")
    assert review["kind"] == "approve_submit", [q["label"] for q in review.get("questions", [])]
    shown = {f["label"]: f for f in review["filled"]}
    full, boot = shown["How many years of experience as Full stack developer?"], shown["How many years of experience you have in Micro-services/ Spring Boot?"]
    assert full["value"] in {"3.4", "3.3"} and "Worked out from your resume: Initech since August 2024; Interviewer, August 2023 to July 2024" == full["check"]
    assert boot["value"] == "0-3yrs" and boot["check"] and shown["Are you currently working?"]["value"] == "Yes"
    assert shown["What is your Current CTC (Fixed and Var)?"]["value"] == "7 LPA" and shown["What is your preferred location?"]["value"] == "Bengaluru", "the job is there"


def repo_save(pg, key, value):
    from app.storage.repository import save_fact

    save_fact(pg, CandidateFact(key=FactKey(key), value=value, status=FactStatus.VERIFIED, source="user:synthetic"))
    pg.commit()


def test_a_phone_country_that_shows_only_its_code_is_no_change_of_the_user_s():
    """24 December, Celonis: after Take control the app took "+91" for the user's own choice and couldn't find it in the list."""
    from app.workflow.application_graph import _users_changes

    def box(shown):
        return {"e1": FormField("e1", "combobox", "Country", shown, None, None, False, True, False)}

    state = {"filled": [{"key": "k", "value": "India +91"}]}
    assert _users_changes(state, box("+91"), {"e1": "k"}, {}) == {}
    assert _users_changes(state, box("+1"), {"e1": "k"}, {}) == {"k": "+1"}
    assert _users_changes(state, box("Nepal +977"), {"e1": "k"}, {}) == {"k": "Nepal +977"}


# ------------------------------------------------------------------ Rubrik's form, the same night


STUDY = {"kind": "education", "title": "Bachelor of Technology, Electronics & Telecommunication Engineering", "organization": "Example University of Technology (EUT), Burla",
         "start_date": "2019-08-01", "end_date": "2023-07-31"}


@pytest.mark.parametrize("question, answer", [
    ("University", "Example University of Technology"), ("College Name*", "Example University of Technology"), ("School/University", "Example University of Technology"),
    ("Which university did you attend?", "Example University of Technology"), ("Degree", "Bachelor of Technology"), ("Major", "Electronics & Telecommunication Engineering"),
    ("Field of study", "Electronics & Telecommunication Engineering"), ("University email", None), ("Are you a university student?", None), ("School of thought you follow", None),
])
def test_school_degree_and_field_from_the_education_entry(question, answer):
    from app.profile.history import education_answer

    known = education_answer([STUDY, *WORK], question)
    assert (known.value if known else None) == answer


def test_an_answer_for_school_answers_university_too(pg):
    from app.profile.recall import recall
    from app.profile.store import approve_answer

    approve_answer(pg, "school", "Example University", [])
    found = recall(pg, None, "University")
    assert found.answer == "Example University" and found.sure and recall(pg, None, "University email") is None


async def test_rubrik_s_form_asks_nothing(pg, tmp_path):
    from tests.test_remembering import FIRST, form, resume, run

    for key, value in (("full_name", "Asha Rao"), ("gender", "Female")):
        repo_save(pg, key, value)
    save_item(pg, ProfileItem(**STUDY, status=FactStatus.VERIFIED, source="user:synthetic"))
    resume(pg, "Built REST APIs in Java")
    doc = pg.execute("SELECT id FROM documents").fetchone()["id"]
    pg.execute("INSERT INTO chunks (document_id, ordinal, section, text) VALUES (%s, 1, 'ACHIEVEMENTS', %s)", (doc, "\u2022 LeetCode: Knight | Peak Rating: 1802\n\u2022 Solved 800+ problems across platforms."))
    pg.commit()
    page = form(FIRST, ("Please Review the NDA and indicate your agreement by typing your full name below", ()), ("University", ()),
                ("What do you identify as?", ("Male", "Female", "Prefer not to say")), ("Achievements/Accomplishments you are proud of", ()))
    _, _, seen = await run(pg, tmp_path, page, "Acme", "r1")
    if seen["kind"] == "needs_input":  # only the draft is confirmed; the island's flow types it in without asking
        assert [(q["label"], q["outcome"]) for q in seen["questions"]] == [("Achievements/Accomplishments you are proud of", "confirm_generated")]
        assert seen["questions"][0]["proposed"] == "LeetCode: Knight, Peak Rating: 1802. Solved 800+ problems across platforms."
    assert page.find("e4").value == "Example University of Technology" and page.find("e5").selected == "Female"
    assert not page.find("e3").value, "the agreement goes on the form with the press that sends"


def test_an_explanation_in_brackets_is_not_the_question():
    """Okta's question about relatives explains "personal relationship (including sexual and/or romantic ...)"."""
    from app.forms.classifier import FieldKind, classify

    label = ("To the best of your knowledge, do you have any family members / relatives or personal relationships at Okta or at any suppliers, partners, or vendors that have a business "
             "relationship with Okta? (For purposes of this question, a \u201cfamily member\u201d is defined as close personal friends (including sexual and/or romantic relationships), close relatives")
    found = classify(_field(label, options=("Yes", "No")), company="Okta")
    assert found.kind is FieldKind.FACT and found.key is FactKey.KNOWS_SOMEONE, found


# ------------------------------------------------------------------ HackerRank's form: what the app got wrong there


STACKS = ["Node.js / JavaScript / TypeScript", "Python / Django / Flask", "Java / Spring Boot / Kotlin", "Go", "Other"]


def test_the_main_backend_stack_is_the_one_worked_with_longest(pg):
    """It took the first one on the form that the resume names, Node.js, for someone whose job is Java."""
    from app.llm.pick_choice import named_skills, pick_choice

    listed = ["React", "Node.js", "JavaScript", "Python", "Flask", "Java", "Spring Boot"]
    got = pick_choice(pg, None, None, "Which primary backend language/stack are you most proficient in?", STACKS, skills=listed, items=WORK)
    assert got.values == ["Java / Spring Boot / Kotlin"] and "Initech" in got.because
    assert pick_choice(pg, None, None, "Which programming language are you most comfortable with?", ["C++", "JavaScript", "Python", "Java"], skills=listed, items=WORK).values == ["Java"]
    # Nothing dated says it: the order of the skills on the resume does.
    assert pick_choice(pg, None, None, "Which frontend framework are you most proficient in?", ["Angular", "Vue", "React"], skills=listed, items=[]).values == ["React"]
    assert named_skills(pg, "What is your primary programming language?", listed, WORK) == "Java"
    assert re.fullmatch(r"Java, \d+(\.\d)? years", named_skills(pg, "What is the primary programming language? how many years? (Golang OR Java  OR C++ )", listed, WORK))
    assert named_skills(pg, "What is your primary programming language?", listed, []) is None


def test_the_total_without_internships_is_the_jobs_alone():
    ranges = ["0-2", "2-3", "3-4", "5-7", "7+"]
    intern = {"kind": "internship", "title": "Intern", "organization": "Hooli", "start_date": "2024-01-01", "end_date": "2024-07-31"}
    got = years_answer([*WORK, intern], "What is your total years of experience? (excluding internships)", ranges, total=3.4, today=TODAY)
    assert got[0] == "2-3" and "Initech" in got[1] and "Hooli" not in got[1]
    assert years_answer([intern], "What is your total years of experience? (excluding internships)", ranges, total=3.4, today=TODAY) is None
    assert subject("What is your total years of experience? (excluding internships)") is None
    assert subject("What is your total years of experience?") is FactKey.TOTAL_EXPERIENCE_YEARS


# ------------------------------------------------------------------ Coinbase's form: jobs and schools


def boxes(*labels):
    roles = {"month": "combobox", "Current role": "checkbox", "School": "combobox", "Degree": "combobox"}
    return [FormField(f"e{n}", next((r for k, r in roles.items() if k in label), "textbox"), label, None, None, False if "Current" in label else None, False, True, False)
            for n, label in enumerate(labels)]


JOB = ("Company name*", "Title*", "Start date month*", "Start date year*", "End date month*", "End date year*", "Current role")
SCHOOL = ("School*", "Degree*", "Discipline*", "Start date month*", "Start date year*", "End date month*", "End date year*")


def test_dates_belong_to_the_company_or_the_school_above_them():
    from app.profile.history import job_and_school

    fields = boxes("First Name*", *JOB, *SCHOOL, "Are you at least 18 years of age?*", "Start date year")
    got = job_and_school(fields, [STUDY, *WORK])
    said = {fields[int(ref[1:])].label.strip("* ") + (" (job)" if int(ref[1:]) <= len(JOB) else ""): k.value for ref, k in got.known.items()}
    assert said == {"Company name (job)": "Initech", "Title (job)": "Engineer", "Start date month (job)": "August", "Start date year (job)": "2024", "Current role (job)": "true",
                    "Start date month": "August", "Start date year": "2019", "End date month": "July", "End date year": "2023"}
    assert got.moot == {"e5", "e6"} and got.job_boxes == {f"e{n}" for n in range(1, 8)}, "a current job has no end; and nothing after another question belongs to a block"
    second = job_and_school(boxes(*JOB, *JOB), [*WORK, {"kind": "internship", "title": "Intern", "organization": "Hooli", "start_date": "2024-01-15", "end_date": "2024-07-31"}])
    assert second.known["e7"].value == "Hooli" and second.known["e11"].value == "July" and second.known["e12"].value == "2024" and "e13" not in second.known
    third = job_and_school(boxes(*JOB, *JOB), WORK)
    assert not {r for r in third.known if int(r[1:]) >= 7} and "e7" in third.job_boxes, "one job in the profile: the second block is asked about, never filled from a school"
    assert not job_and_school(boxes("Company name", "Why do you want to join us?"), WORK).known, "a company name alone is a question of its own"


def test_a_degree_is_matched_by_its_level():
    from app.profile.history import education_answer

    levels = ("High School", "Associate's Degree", "Bachelor's Degree", "Master's Degree", "Master of Business Administration (M.B.A.)", "Doctor of Philosophy (Ph.D.)", "Other")
    pick = lambda title: education_answer([{**STUDY, "title": title}], "Degree").choose(levels)  # noqa: E731
    assert pick("Bachelor of Technology, Electronics") == "Bachelor's Degree" and pick("B.Tech in Computer Science") == "Bachelor's Degree"
    assert pick("M.Tech in Computer Science") == "Master's Degree" and pick("Diploma in Pharmacy") is None


def test_other_is_not_remembered_as_the_university(pg):
    from app.profile.recall import recall

    ask = {"ref": "e1", "label": "School*", "role": "combobox", "options": [], "outcome": "needs_user"}
    for said in ("0 - Other", "o other", "other"):
        remember(pg, [ask], {"e1": said}, {"e1"}, "Acme")
    assert recall(pg, None, "University") is None
    remember(pg, [ask], {"e1": "Example University"}, {"e1"}, "Acme")
    assert recall(pg, None, "University").answer == "Example University"
