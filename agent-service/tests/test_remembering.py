"""An answer given once is not asked for again, however the next company words the question.

The questions in tests/data/real_questions.json are what 214 open forms of the companies in boards.json asked on
24 Dec 2026, sorted by hand once. tests/data/minilm_questions.json holds the search model's own numbers for some of
them, measured on the user's laptop, so these tests need no model.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.autopilot.memory import learn_from_sent, memory_for, remember, typed_value
from app.browser.gateway import BrowserGateway, GatewayConfig
from app.browser.snapshot import FormField
from app.discovery.facts import skills_in
from app.forms.answers import follow_up_value, is_follow_up
from app.forms.choices import equivalent_option, heard_option, match_option
from app.forms.classifier import FieldKind, agreement, classify, signature
from app.forms.planner import JobContext, Outcome, build_plan
from app.forms.topics import only_agrees, personal_topic, subject
from app.llm.client import ScriptedLlm
from app.llm.pick_choice import named_skills, pick_choice
from app.profile.models import CandidateFact, CandidateProfile, FactKey, FactStatus
from app.profile.recall import SURE, gist, recall, set_apart
from app.profile.store import approve_answer, find_approved_answer
from app.rag.embed import cosine
from app.storage import repository as repo
from app.workflow.application_graph import Services, build_application_graph
from tests.fakes import El, FakeMcp, FakePage

DATA = Path(__file__).parent / "data"
QUESTIONS = json.loads((DATA / "real_questions.json").read_text(encoding="utf-8"))
VECTORS = json.loads((DATA / "minilm_questions.json").read_text(encoding="utf-8"))


class Recorded:
    """The search model, played back."""

    model = "all-minilm"

    def embed(self, texts):
        far = [1.0] + [0.0] * 383  # a question that wasn't measured is like none of them
        return [VECTORS.get(t, far) for t in texts]


def facts(**values) -> CandidateProfile:
    return CandidateProfile.from_facts([CandidateFact(key=FactKey(k), value=v, status=FactStatus.VERIFIED, source="user:t") for k, v in values.items()])


def field(label, options=(), role=None, ref="e1") -> FormField:
    return FormField(ref=ref, role=role or ("combobox" if options else "textbox"), label=label, value=None, placeholder=None, checked=None, disabled=False,
                     required=True, invalid=False, options=tuple(options))


def decide(label, profile, options=(), job=JobContext(), role=None):
    return build_plan([field(label, options, role)], profile, None, job).decisions[0]


JOB = JobContext(company="Smartsheet", place="Bengaluru, India", found_by_app=True, employers=("Infosys",))

# ------------------------------------------------------------------ what a question is about


def test_the_questions_of_real_forms_are_sorted_as_they_were_by_hand():
    wrong = []
    for label, company, options, want in QUESTIONS:
        got = "agree" if only_agrees(options) else personal_topic(label) or subject(label, company=company, techs=bool(skills_in(label)))
        if (str(got) if got else None) != want:
            wrong.append((label[:80], want, str(got)))
    assert not wrong, wrong[:10]
    assert sum(q[3] is not None for q in QUESTIONS) > 330  # of 639 different wordings


@pytest.mark.parametrize("label, key", [
    ("What is your current CTC? (Split it in Fixed + variable + stocks)", FactKey.CURRENT_CTC),
    ("What is your current compensation", FactKey.CURRENT_CTC),
    ("What is your expected compensation?", FactKey.EXPECTED_CTC),
    ("What is your official notice period? If serving kindly mention the last working day?", FactKey.NOTICE_PERIOD_DAYS),
    ("Which is your current Location?", FactKey.CURRENT_CITY),
    ("How many years of experience?", FactKey.TOTAL_EXPERIENCE_YEARS),
    ("Do you know anyone who works at Smartsheet?", FactKey.KNOWS_SOMEONE),
])
def test_what_the_user_was_asked_again_that_night_is_known(label, key):
    assert classify(field(label)).key is key


@pytest.mark.parametrize("label", [
    "How many years of experience do you have in Python?", "What is your most recent bonus pay/unvested stock option? (in INR)", "Current Variable Remuneration",
    "What is your non - compete period? (in months)", "Are you a close relative of a government official?", "Will you require relocation support?",
    "Name of your emergency contact", "What does \"The Best Team Wins\" mean to you?", "If you answered yes, please indicate the details",
])
def test_a_question_that_only_looks_alike_is_not_answered_from_the_profile(label):
    assert classify(field(label)).key is None


# ------------------------------------------------------------------ filling from what is saved


def test_the_smartsheet_form_that_asked_twelve_questions():
    """24 Dec 2026, 02:25. With gender said once, eleven of the twelve no longer stop the user."""
    me = facts(current_ctc="6.5 LPA", expected_ctc="10 LPA", current_city="Bangalore", country="India", gender="Male", transgender="No",
               ethnicity="South Asian (Bangladeshi / Bhutanese / Indian / Nepali / Pakistani / Sri Lankan)", veteran="No", knows_someone_there="No")
    dont = "I don't wish to answer"
    form = [
        ("Do you know anyone who works at Smartsheet?", (), "No"),
        ("How did you hear about us?", ("Employee Referral", "Google", "LinkedIn", "Other Job Board", "Smartsheet Careers Site", "Other"), "Smartsheet Careers Site"),
        ("Which is your current Location?", (), "Bangalore"),
        ("What is your current compensation", (), "6.5 LPA"),
        ("What is your expected compensation?", (), "10 LPA"),
        ("I identify my gender as:", ("Male", "Female", "Non-binary (inclusive of bigender)", dont), "Male"),
        ("I identify as transgender:", ("No", "Yes", dont), "No"),
        ("I identify my race / ethnicity as (select all that apply):", ("Alaska Native / American Indian / Native American", "East Asian (Chinese / Korean)",
                                                                       "South Asian (Bangladeshi / Bhutanese / Indian / Nepali / Pakistani / Sri Lankan)", dont),
         "South Asian (Bangladeshi / Bhutanese / Indian / Nepali / Pakistani / Sri Lankan)"),
        ("My veteran status is:", ("Yes, I am a veteran", "No, I am not a veteran", dont), "No, I am not a veteran"),
    ]
    for label, options, want in form:
        d = decide(label, me, options, JOB)
        assert d.outcome is Outcome.FILL and d.action.value == want, (label, d.outcome, d.reason)
    for label, options in (("Applicant Privacy Notice", ("I acknowledge receipt of the Applicant Privacy Notice.",)),
                           ("By checking this box, I consent to Smartsheet collecting my responses", ())):
        f = field(label, options, None if options else "checkbox")
        assert classify(f).kind is FieldKind.DECLARATION and agreement(f) in {"true", *options}


def test_a_personal_answer_is_never_worked_out():
    me = facts(full_name="Asha Rao", current_city="Bangalore", country="India")
    for label in ("Gender", "Race", "VeteranStatus", "Do you have a disability?"):
        assert decide(label, me, ("Yes", "No"), JOB).outcome is Outcome.USER_ONLY


@pytest.mark.parametrize("saved, options, want", [
    ({"gender": "Male"}, ("Female", "Male", "Others"), "Male"),
    ({"gender": "Male"}, ("Woman", "Man", "Non-binary"), "Man"),
    ({"gender": "Male"}, ("Agender", "Cis-man", "Cis-woman", "Trans-man"), None),              # says more than was saved
    ({"gender": "Male", "transgender": "No"}, ("Agender", "Cis-man", "Cis-woman", "Trans-man"), "Cis-man"),
    ({"gender": "I don't wish to answer"}, ("Male", "Female", "Decline To Self Identify"), "Decline To Self Identify"),
])
def test_gender_in_the_form_s_own_words(saved, options, want):
    d = decide("Gender", facts(**saved), options)
    assert (d.action.value if d.action else None) == want


@pytest.mark.parametrize("key, value, options, want", [
    ("ethnicity", "South Asian (Indian / Nepali)", ("White", "Asian", "Two or More Races", "American Indian or Alaska Native"), "Asian"),
    ("ethnicity", "Asian", ("East Asian", "South Asian", "White"), None),                       # which one wasn't said
    ("veteran", "No", ("I am not a protected veteran", "I identify as one or more of the classifications of a protected veteran", "I don't wish to answer"), "I am not a protected veteran"),
    ("disability", "No", ("Yes, I have a disability, or have had one in the past", "No, I do not have a disability and have not had one in the past", "I do not want to answer"),
     "No, I do not have a disability and have not had one in the past"),
    ("visa_sponsorship", "No", ("No", "Yes, Netherlands Highly Skilled Migrant", "Yes, EU Blue Card"), "No"),
    ("work_authorization", "Yes", ("Yes, no restriction.", "Yes, but I will need sponsorship in the future.", "No, I need sponsorship now."), "Yes, no restriction."),
    ("notice_period_days", 60, ("Immediate", "15 Days - 30 days", "30 Days - 45 days", "45 Days - 60 days", "60 days - 90 days"), "45 Days - 60 days"),
    ("notice_period_days", 60, ("15 days", "30 days", "60 days", "90 days"), "60 days"),
    ("total_experience_years", 2.3, ("0-5yrs", "5-7yrs", "7-10yrs", "13yrs+"), "0-5yrs"),
    ("total_experience_years", 2.3, ("Fresher", "0-1 Years", "1+ Years", "2+ Years", "3+ Years"), "2+ Years"),
    ("total_experience_years", 2.3, ("Less Than 3 years", "4", "5", "6"), "Less Than 3 years"),
    ("total_experience_years", 2.3, ("0 Years", "1 Years", "2 Years", "3 Years"), "2 Years"),
    ("total_experience_years", 2.3, ("3 to 4 Years", "4 to 5 years"), None),
    ("state", "Karnataka", ("N/A", "Alabama", "Alaska"), "N/A"),
    ("current_city", "Bangalore", ("United States", "Hyderabad, Telangana, India", "Any other locations in India"), "Any other locations in India"),
])
def test_the_choice_that_says_the_same(key, value, options, want):
    fact = CandidateFact(key=FactKey(key), value=value, status=FactStatus.VERIFIED, source="user:t")
    assert match_option(fact, options)[0] == want


@pytest.mark.parametrize("label, role, want", [
    ("Current CTC (In Lakhs - INR)", "textbox", "6.5"), ("What is your current fixed annual CTC (in INR)?", "textbox", "650000"),
    ("Current CTC?", "textbox", "6.5 LPA"), ("Current CTC", "spinbutton", None),                 # a bare number could mean either
])
def test_pay_in_the_unit_the_form_asks_for(label, role, want):
    d = decide(label, facts(current_ctc="6.5 LPA"), role=role)
    assert (d.action.value if d.action else None) == want


def test_permission_to_work_counts_for_the_country_it_was_said_about():
    me = facts(work_authorization="Yes", visa_sponsorship="No", country="India")
    here = "Are you legally authorized to work in the country where the job is located?"
    assert decide(here, me, ("Yes", "No"), JOB).outcome is Outcome.FILL
    assert decide(here, me, ("Yes", "No"), JobContext(company="Acme", place="London, UK")).outcome is Outcome.NEEDS_APPROVAL
    assert decide("Are you authorized to work in the United States?", me, ("Yes", "No"), JOB).outcome is Outcome.NEEDS_APPROVAL
    assert decide("Do you now require sponsorship (e.g. U.S. F-1, H-1B)?", me, ("Yes", "No"), JOB).action.value == "No"


@pytest.mark.parametrize("label, options, want", [
    ("Have you ever been employed by Smartsheet?", ("Yes", "No"), "No"),
    ("Have you previously worked for Smartsheet or its affiliates?", ("Former Employee", "Former Intern", "N/A"), "N/A"),
    ("Are you currently based in Pune?", (), "No"), ("Are you currently residing in Bangalore?", (), "Yes"),
    ("The work location is Hyderabad. Would you be comfortable working?", ("Yes", "No"), "Yes"),
    ("Are you open to relocation to Pune? (Yes/No)", ("Yes", "No"), "Yes"), ("Are you willing to relocate to Chennai?", ("Yes", "No"), None),
    ("What location do you intend to work out of?", ("Canada", "France", "India"), "India"),
    ("How did you hear about this job?", ("Built In", "Campus Event", "Company Website", "Diversity Job Board"), "Company Website"),
    ("How did you hear about us?", ("Glassdoor", "Indeed", "LinkedIn"), None),                    # none of them is true
])
def test_what_follows_from_the_job_and_the_profile(label, options, want):
    me = facts(current_city="Bangalore", country="India", preferred_locations=["Bangalore", "Pune", "Hyderabad"])
    d = decide(label, me, options, JOB)
    assert (d.action.value if d.action and d.outcome is Outcome.FILL else None) == want


def test_an_employer_on_the_resume_is_not_denied():
    assert decide("Have you ever worked at Infosys?", facts(), ("Yes", "No"), JobContext(company="Infosys", employers=("Infosys Limited",))).outcome is Outcome.NEEDS_USER


def test_where_the_job_was_found():
    assert heard_option(["Careers Website", "LinkedIn", "Indeed"], "Twilio") == "Careers Website"
    assert heard_option(["LinkedIn", "Other"], "Acme") == "Other" and heard_option(["LinkedIn", "Indeed"], "Acme") is None


def test_agreeing_and_signing_only_where_it_is_one_clear_choice():
    yes_no = field("I agree to the processing of my personal data in accordance with the Privacy Policy.", ("Yes", "No"))
    assert classify(yes_no).kind is FieldKind.DECLARATION and agreement(yes_no) == "Yes"
    assert agreement(field("Do you consent to your application being evaluated with an AI tool", ("Opt in", "Opt out"))) is None  # a real choice
    assert signature("I HAVE READ THE CERTIFICATION ABOVE. Please type your name and the date.", "Asha Rao", "24 Dec 2026") == "Asha Rao, 24 Dec 2026"
    assert signature("I agree to the terms", "Asha Rao", "24 Dec 2026") is None


def test_more_only_after_a_yes():
    q = 'If you answered "yes" to above question, please provide additional context.'
    assert is_follow_up(q) and follow_up_value(q, "No") == "N/A" and follow_up_value(q, "Yes") is None and follow_up_value(q, None) is None


# ------------------------------------------------------------------ the same question in other words


def test_the_search_model_and_the_guard_together():
    pairs = [("Which cloud platforms have you worked with?", "Which cloud infrastructure platforms have you worked on?", True),
             ("How many years have you worked with Java?", "How many years of Java experience do you have?", True),
             ("What is the highest level of education you have obtained?", "What is your highest level of education?", True),
             ("What is your current annual base compensation?", "What is your expected annual base compensation?", False),
             ("Address Line 1", "Address Line 2", False)]
    for a, b, same in pairs:
        close = cosine(VECTORS[gist(a)], VECTORS[gist(b)])
        assert close >= SURE  # the model alone would have taken all five for the same question
        assert (not set_apart(gist(a), gist(b))) is same, (a, b)


@pytest.mark.parametrize("a, b", [
    ("Years of experience in Java", "Years of experience in Python"), ("Are you okay with 3 days in office?", "Are you okay with 5 days in office?"),
    ("Do you have experience in Spark?", "How many years of experience do you have in Spark?"), ("Current fixed pay", "Current variable pay"),
    ("Do you meet the basic qualifications?", "Do you meet the preferred qualifications?"), ("Are you open to work from Noida?", "Are you open to work from Pune?"),
])
def test_what_turns_one_question_into_another(a, b):
    assert set_apart(a, b)


def test_recall_by_words_then_by_meaning(pg):
    approve_answer(pg, "how many years have you worked with java", "2", [])
    approve_answer(pg, "address line 1", "12 Lake Road", [])
    exact = recall(pg, None, "How many years have you worked with Java?")
    assert exact and exact.sure and exact.answer == "2"
    alike = recall(pg, Recorded(), "How many years of Java experience do you have?")
    assert alike and alike.sure and alike.answer == "2" and alike.score < 1
    assert recall(pg, Recorded(), "Address Line 2") is None                                        # close in meaning, another box
    assert recall(pg, None, "How many years of Java experience do you have?") is None               # no model: only the same words


# ------------------------------------------------------------------ what is kept


@pytest.mark.parametrize("key, typed, stored", [
    (FactKey.NOTICE_PERIOD_DAYS, "2 months", 60), (FactKey.NOTICE_PERIOD_DAYS, "60", 60), (FactKey.NOTICE_PERIOD_DAYS, "Two months", 60),
    (FactKey.NOTICE_PERIOD_DAYS, "My notice period is 60 days.", 60), (FactKey.NOTICE_PERIOD_DAYS, "sixty days notice", 60), (FactKey.NOTICE_PERIOD_DAYS, "a month", 30),
    (FactKey.NOTICE_PERIOD_DAYS, "60 days (negotiable)", 60), (FactKey.NOTICE_PERIOD_DAYS, "Immediate", 0), (FactKey.NOTICE_PERIOD_DAYS, "30 to 60 days", None), (FactKey.CURRENT_CTC, "6.5", "6.5 LPA"),
    (FactKey.CURRENT_CTC, "650000", "6.5 LPA"), (FactKey.VETERAN, "No, I am not a veteran", "No"), (FactKey.GENDER, "Male", "Male"),
    (FactKey.VETERAN, "I don't wish to answer", "I don't wish to answer"),
])
def test_an_answer_is_kept_so_that_other_forms_can_use_it(key, typed, stored):
    assert typed_value(key, typed) == stored


def test_a_personal_answer_is_kept_once_said_and_a_consent_never(pg):
    gender = {"ref": "e1", "label": "I identify my gender as:", "role": "combobox", "options": ["Male", "Female"], "outcome": "user_only", "kind": "personal"}
    consent = {"ref": "e2", "label": "I agree to the privacy policy", "role": "checkbox", "options": [], "outcome": "user_only", "kind": "declaration"}
    assert memory_for(gender).default and memory_for(consent) is None
    assert remember(pg, [gender, consent], {"e1": "Male", "e2": "true"}, {"e1", "e2"}, "Acme") == [gender["label"]]
    assert repo.load_profile(pg).fillable(FactKey.GENDER).value == "Male"


def test_this_form_s_way_of_saying_it_does_not_replace_what_is_saved(pg):
    q = {"ref": "e1", "label": "Current CTC", "role": "combobox", "options": ["11 LPA", "12 LPA"], "outcome": "needs_user", "saved": "6.5 LPA"}
    remember(pg, [q], {"e1": "11 LPA"}, {"e1"}, "Acme")
    assert repo.load_profile(pg).fillable(FactKey.CURRENT_CTC) is None and find_approved_answer(pg, "Current CTC")["answer"] == "11 LPA"


def test_what_the_app_worked_out_and_the_user_sent_is_known_next_time(pg):
    filled = [{"label": "Rate your Java", "value": "Advanced", "source": "picked by the model: Built APIs in Java", "role": "combobox", "options": ["Basic", "Advanced"]},
              {"label": "Which primary language are you most proficient in?", "value": "Node.js", "source": "picked: on your resume", "role": "combobox", "options": ["Java", "Node.js"]},
              {"label": "Full Name", "value": "Asha Rao", "source": "user:t"},
              {"label": "Why do you want to join us?", "value": "Because", "source": "generated:confirmed"}]
    assert learn_from_sent(pg, filled, "Acme") == 1
    assert find_approved_answer(pg, "Rate your Java")["answer"] == "Advanced"
    assert find_approved_answer(pg, "Which primary language are you most proficient in?") is None, "a rule picks anew each time, so its mistake doesn't stay"


# ------------------------------------------------------------------ picked by the resume


def resume(pg, *lines):
    doc = pg.execute("INSERT INTO documents (kind, title, version, original_name, stored_path, sha256, mime) VALUES ('resume', 'R', 1, 'r.pdf', 'r', %s, 'application/pdf') RETURNING id",
                     (str(hash(lines))[:60],)).fetchone()["id"]
    pg.execute("INSERT INTO chunks (document_id, ordinal, section, text) VALUES (%s, 0, 'Experience', %s)", (doc, "\n".join("\u2022 " + x for x in lines)))
    pg.commit()


def test_a_list_of_technologies_is_picked_by_name(pg):
    resume(pg, "Built REST APIs in Java and Spring Boot for a telecom client on AWS")
    some = dict(skills=["Java", "React"])
    assert pick_choice(pg, None, None, "Which programming languages are you comfortable with?", ["Python", "Java", "GoLang", "Others"], **some).values == ["Java"]
    assert pick_choice(pg, None, None, "Do you have experience in Python/ Java/ Go?", ["Yes", "No"], **some).values == ["Yes"]
    assert pick_choice(pg, None, None, "Do you have experience in Python and Java?", ["Yes", "No"], **some) is None   # Python isn't there: only the user knows
    assert pick_choice(pg, None, None, "Do you have experience in Scala?", ["Yes", "No"], **some) is None              # never a No on its own
    assert named_skills(pg, "Which cloud platforms have you worked with hands on?", ["Java"]) == "AWS"
    assert named_skills(pg, "Which AI tools do you use daily, and for what tasks?", ["Java"]) is None


def test_a_scale_is_the_model_s_only_with_a_line_that_shows_it(pg):
    resume(pg, "Built an agent that fills job forms with a local language model")
    scale = ["1 - Not familiar at all", "3 - Moderately familiar", "4 - Very familiar", "5 - Expert level"]
    ask = "How would you rate your overall familiarity with artificial intelligence (AI) concepts and tools?"
    llm = ScriptedLlm({"pick_choice": [json.dumps({"line": 1, "choice": 3}), json.dumps({"line": 0, "choice": 4}), json.dumps({"line": 1, "choice": 9})]})
    got = pick_choice(pg, llm, None, ask, scale, skills=[])
    assert got.values == ["4 - Very familiar"] and "Built an agent" in got.because
    assert pick_choice(pg, llm, None, ask, scale, skills=[]) is None and pick_choice(pg, llm, None, ask, scale, skills=[]) is None


@pytest.mark.parametrize("label", ["Do you require visa sponsorship to work with us?", "What is your notice period?", "Are you comfortable working from our office?",
                                   "How many years of experience do you have in Java?", "Have you ever been convicted of a crime?"])
def test_what_only_the_user_knows_never_goes_to_the_model(pg, label):
    assert pick_choice(pg, ScriptedLlm({}), None, label, ["Yes", "No"], skills=["Java"]) is None


# ------------------------------------------------------------------ the whole way: asked on the first form, not on the second


SECOND = "https://jobs.other.example/apply/7"
FIRST = "https://jobs.acme.example/apply/1"


def form(url, *questions):
    boxes = [El("textbox", "Full Name", "e2", required=True)]
    for i, (label, options) in enumerate(questions, 3):
        boxes.append(El("combobox", label, f"e{i}", options=["Select...", *options], required=True) if options else El("textbox", label, f"e{i}", required=True))
    return FakePage(url=url, title="t", heading="Engineer", elements=[*boxes, El("button", "Submit application", "e90")])


async def run(pg, tmp_path, page, company, task, llm=None):
    gw = BrowserGateway(FakeMcp(page), GatewayConfig(frozenset({"jobs.acme.example", "jobs.other.example"}), tmp_path, frozenset({".pdf"}), 10_000))
    await gw.connect()
    job = repo.upsert_job(pg, source="greenhouse:acme", source_job_id=page.url, url=page.url, company=company, title="Engineer", location="Bengaluru, India")
    graph = build_application_graph(gw, repo.load_profile(pg), InMemorySaver(), Services(conn=pg, embedder=Recorded(), llm=llm, guess_fields=False))
    cfg = {"configurable": {"thread_id": task}, "recursion_limit": 40}
    return graph, cfg, (await graph.ainvoke({"task_id": task, "url": page.url, "job_id": job, "company": company, "title": "Engineer"}, cfg))["__interrupt__"][0].value


async def test_asked_on_the_first_form_and_filled_on_the_second(pg, tmp_path):
    for key, value in (("full_name", "Asha Rao"), ("current_city", "Bangalore"), ("country", "India")):
        repo.save_fact(pg, CandidateFact(key=FactKey(key), value=value, status=FactStatus.VERIFIED, source="user:t"))
    pg.commit()
    first = form(FIRST, ("Current CTC", ()), ("I identify my gender as:", ("Male", "Female")), ("How many years have you worked with Java?", ()),
                 ("Have you ever been employed by Acme?", ("Yes", "No")))
    _, _, ask = await run(pg, tmp_path, first, "Acme", "t1")
    labels = [q["label"] for q in ask["questions"]]
    assert labels == ["Current CTC", "I identify my gender as:", "How many years have you worked with Java?", "Have you ever been employed by Acme?"]
    said = dict(zip([q["ref"] for q in ask["questions"]], ["6.5", "Female", "2", "No"]))
    remember(pg, ask["questions"], said, set(said), "Acme")

    second = form(SECOND, ("What is your current compensation (Fixed+Variable) ?", ()), ("Gender", ("Man", "Woman", "Decline to self-identify")),
                  ("How many years of Java experience do you have?", ()), ("How did you hear about us?", ("LinkedIn", "Other Careers Site", "Other")))
    graph, cfg, review = await run(pg, tmp_path, second, "Other", "t2")
    assert review["kind"] == "approve_submit", review.get("questions")
    shown = {f["label"]: f for f in review["filled"]}
    assert shown["What is your current compensation (Fixed+Variable) ?"]["value"] == "6.5 LPA" and shown["Gender"]["value"] == "Woman"
    assert shown["How many years of Java experience do you have?"]["value"] == "2" and shown["How did you hear about us?"]["value"] == "Other Careers Site"
    assert shown["Gender"]["check"] and shown["Gender"]["options"] == ["Man", "Woman", "Decline to self-identify"]  # stands out, and can be changed
    # A change on the review goes on the form and is reviewed again.
    again = (await graph.ainvoke(Command(resume={"answers": {shown["How many years of Java experience do you have?"]["ref"]: "3"}}), cfg))["__interrupt__"][0].value
    assert next(f for f in again["filled"] if "Java" in f["label"])["value"] == "3" and second.find("e5").value == "3"


async def test_a_choice_picked_from_the_resume_stands_out_on_the_review(pg, tmp_path):
    repo.save_fact(pg, CandidateFact(key=FactKey.FULL_NAME, value="Asha Rao", status=FactStatus.VERIFIED, source="user:t"))
    resume(pg, "Built an agent that fills job forms with a local language model")
    label, scale = "How would you rate your familiarity with AI tools?", ("1 - Not familiar", "4 - Very familiar")
    page = form(FIRST, (label, scale))
    _, _, review = await run(pg, tmp_path, page, "Acme", "t3", ScriptedLlm({"pick_choice": [json.dumps({"line": 1, "choice": 2})]}))
    assert review["kind"] == "approve_submit", review.get("questions")
    row = next(f for f in review["filled"] if f["label"] == label)
    assert row["value"] == "4 - Very familiar" and "Built an agent" in row["check"] and page.find("e3").selected == "4 - Very familiar"


def test_equivalent_answers():
    assert equivalent_option("No", ["Yes, I have", "No, I have not"]) == "No, I have not"
    assert equivalent_option("2", ["0-1yr", "1-2yrs", "2-3yrs"]) == "2-3yrs" and equivalent_option("Advanced", ["Low", "High"]) is None
