"""Job pages read by rules (app/discovery/facts.py), and companies' public job feeds (app/discovery/boards.py)."""

import json

import httpx
import pytest

from app.discovery.boards import Board, OpenJob, board_of, plain, search, why_not
from app.discovery.facts import company_from, enough, job_facts, skills_in
from app.matching.engine import match_job

PAGE = """About Riverstone
We were founded in 2015 and have 10 years of growth behind us.
What you will do
Build and run backend services with product managers.
What you will need
2 to 5 years of professional experience building backend services.
Strong Java, including concurrency.
Production experience with Spring Boot.
Good knowledge of PostgreSQL.
Nice to have
Kafka or RabbitMQ.
Docker and Kubernetes.
What we offer
24 days of leave. Python meetups every month."""


def test_required_preferred_and_years():
    f = job_facts(PAGE, title="Software Engineer", company="Riverstone", location="Hyderabad (hybrid)")
    assert f.required_skills == ["Java", "Concurrency", "Spring Boot", "PostgreSQL"]
    assert f.preferred_skills == ["Kafka or RabbitMQ", "Docker", "Kubernetes"]
    assert (f.experience_min_years, f.experience_max_years) == (2, 5) and f.work_mode == "hybrid" and enough(f)


@pytest.mark.parametrize("text, years", [
    ("Requirements\n5+ years of experience in software development\n2+ years of experience with Java", (5, None)),
    ("0 to 3 years of experience in software engineering", (0, 3)),
    ("Up to 2 years of experience", (0, 2)),
    ("Experience: 3-6 yrs", (3, 6)),
    ("We have served customers for 20 years.", (None, None)),
])
def test_years(text, years):
    f = job_facts(text, title="Engineer", company="Acme")
    assert (f.experience_min_years, f.experience_max_years) == years


@pytest.mark.parametrize("text, skills", [
    ("Our go to market team", []), ("Services written in Go, Java", ["Go", "Java"]), ("JavaScript and Java 17", ["JavaScript", "Java"]),
    ("React Native", ["React Native"]), ("a swift reply", []), ("We rest on Sundays", []), ("RESTful APIs", ["REST APIs"]),
])
def test_words_that_only_look_like_skills(text, skills):
    assert skills_in(text) == skills


def test_one_of_several_is_met_by_any():
    f = job_facts("Requirements\nGood knowledge of Java or Python\nExperience with SQL", title="Engineer", company="Acme")
    assert f.required_skills == ["Java or Python", "SQL"]
    m = match_job(f, skills={"Java"}, experience_years=2, preferences={})
    assert m.missing_required == ["SQL"]


@pytest.mark.parametrize("title, heading, company", [
    ("Job Application for Associate Engineer at Acme Payments", "Associate Engineer", "Acme Payments"),
    ("CRED - Backend Engineer II", "Backend Engineer II", "CRED"),
    ("Java Developer - Bangalore | Beta Careers", "Java Developer", "Beta"),
    ("Careers", "Engineer", ""),
])
def test_the_company_in_a_page_title(title, heading, company):
    assert company_from(title, heading) == company


def job(title="Software Engineer", location="Bengaluru, India", text="Requirements\nJava\nSpring Boot\n2-4 years of experience"):
    return OpenJob("greenhouse", "acme", "1", "https://job-boards.greenhouse.io/acme/jobs/1", title, "Acme", location, text)


@pytest.mark.parametrize("change, why", [
    ({}, None), ({"title": "Java Developer"}, None), ({"title": "SDE 2, Backend"}, None), ({"location": "Remote - India"}, None),
    ({"location": "London"}, "elsewhere"), ({"location": "Remote - US"}, "elsewhere"),
    ({"title": "Sales Engineer"}, "another kind of work"), ({"title": "Product Manager"}, "another kind of work"),
    ({"title": "Staff Software Engineer"}, "another level"), ({"title": "Software Engineering Intern"}, "another level"),
    ({"text": "Requirements\nJava\n6+ years of experience"}, "asks for more years"),
    ({"title": "Senior Software Engineer", "text": "Requirements\nJava"}, "asks for more years"),
    ({"title": "Senior Software Engineer"}, None),  # it asks for 2 to 4 years, whatever it is called
])
def test_which_jobs_are_shown(change, why):
    assert why_not(job(**change), cities=["Bangalore", "Pune", "Hyderabad"], years=2.3) == why


class Companies:
    """The public feeds of a few made-up companies. Greenhouse shows a job's text only on the job's own page."""

    def __init__(self):
        self.asked: list[str] = []
        self.busy = 0  # so many times "too many requests" first
        content = "&lt;p&gt;Requirements&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Java&lt;/li&gt;&lt;li&gt;2+ years of experience&lt;/li&gt;&lt;/ul&gt;"
        one = lambda n, title, place: {"id": n, "title": title, "absolute_url": f"https://job-boards.greenhouse.io/acme/jobs/{n}", "location": {"name": place},  # noqa: E731
                                       "company_name": "Acme", "updated_at": "2026-12-20", "content": content}
        self.acme = {j["id"]: j for j in (one(7, "Backend Engineer", "Bangalore"), one(8, "Backend Engineer", "Paris"), one(9, "Account Manager", "Pune"))}
        self.lever = [{"id": "aaaaaaaa-1111-2222-3333-444444444444", "text": "Software Engineer", "categories": {"location": "Pune"},
                       "hostedUrl": "https://jobs.lever.co/beta/aaaaaaaa-1111-2222-3333-444444444444", "descriptionPlain": "We build things.",
                       "lists": [{"text": "Requirements", "content": "<li>Java</li><li>Spring Boot</li>"}]}]
        self.ashby = {"jobs": [{"id": "x1", "title": "Software Engineer", "location": "London", "jobUrl": "https://jobs.ashbyhq.com/gamma/x1", "descriptionPlain": "Java"}]}
        self.http = httpx.Client(transport=httpx.MockTransport(self.reply))

    def reply(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.asked.append(path)
        if self.busy:
            self.busy -= 1
            return httpx.Response(429, headers={"retry-after": "0"})
        if "greenhouse" not in request.url.host:
            return httpx.Response(200, json=self.lever if "lever" in request.url.host else self.ashby)
        if path == "/v1/boards/acme/jobs":
            return httpx.Response(200, json={"jobs": [{k: v for k, v in j.items() if k != "content"} for j in self.acme.values()]})
        job = self.acme.get(int(path.rsplit("/", 1)[-1])) if path.startswith("/v1/boards/acme/jobs/") else None
        return httpx.Response(200, json=job) if job else httpx.Response(500 if "down" in path else 404)


BOARDS = [Board("greenhouse", "acme"), Board("greenhouse", "down", "Down Ltd"), Board("lever", "beta", "Beta"), Board("ashby", "gamma")]


def test_the_three_feeds_and_one_that_is_down():
    web, said = Companies(), []
    found = search(BOARDS, cities=["Bangalore", "Pune"], years=2.3, http=web.http, say=said.append)
    assert [(j.company, j.title) for j in found.jobs] == [("Acme", "Backend Engineer"), ("Beta", "Software Engineer")]
    assert found.looked_at == 5 and found.failed == ["Down Ltd"]
    assert found.jobs[0].facts.required_skills == ["Java"] and found.jobs[0].facts.experience_min_years == 2
    assert [p for p in web.asked if p.startswith("/v1/boards/acme/")] == ["/v1/boards/acme/jobs", "/v1/boards/acme/jobs/7"], "only the text of the job that can fit"
    assert "Checking Down Ltd (2 of 4)" in said and said[-1] == "Reading the jobs that fit (1 of 1)"


def test_a_text_that_is_known_is_read_again_only_after_a_change():
    web = Companies()
    kept = {("greenhouse:acme", "7"): ("2026-12-20", "Requirements\nJava\n6+ years of experience", None)}
    found = search(BOARDS[:1], cities=["Bangalore"], years=2.3, http=web.http, kept=kept)
    assert not found.jobs and web.asked == ["/v1/boards/acme/jobs"] and [j.id for j in found.texts] == ["7"]
    web.acme[7]["updated_at"] = "2026-12-24"
    assert [j.id for j in search(BOARDS[:1], cities=["Bangalore"], years=2.3, http=web.http, kept=kept).jobs] == ["7"]


def test_a_busy_server_is_asked_again_and_a_closed_job_is_left_out(monkeypatch):
    from app.discovery import boards

    monkeypatch.setattr(boards.time, "sleep", lambda s: None)
    web = Companies()
    web.busy = 2
    assert len(search(BOARDS[:1], cities=["Bangalore"], years=2.3, http=web.http).jobs) == 1
    web.acme[7]["id"] = 77  # its own page is gone
    gone = search(BOARDS[:1], cities=["Bangalore"], years=2.3, http=web.http)
    assert not gone.jobs and not gone.failed and not gone.texts


def test_companies_found_on_this_computer_come_after_the_ones_that_came_with_the_app(monkeypatch, tmp_path):
    from app.discovery import boards

    monkeypatch.setattr(boards, "get_settings", lambda: type("S", (), {"state_dir": tmp_path}))
    own = boards.known_boards()
    assert len(own) == len({(b.ats, b.token) for b in own}) >= 125
    more = [{"ats": own[0].ats, "token": own[0].token.upper(), "name": "again"}, {"ats": "greenhouse", "token": "newco", "name": "New Co", "fits": 3}, {"ats": "lever", "token": "other"},
            {"ats": "elsewhere", "token": "x"}, {"ats": "lever", "token": "../../x?y=1"}]
    (tmp_path / "boards.json").write_text(json.dumps(more), encoding="utf-8")
    assert boards.known_boards() == [*own, Board("greenhouse", "newco", "New Co"), Board("lever", "other")]
    (tmp_path / "boards.json").write_text("half a fi", encoding="utf-8")
    assert boards.known_boards() == own


def test_plain_text_and_links():
    assert plain("&lt;p&gt;One&amp;nbsp;two&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Three&lt;/li&gt;&lt;/ul&gt;") == "One two\nThree"
    assert board_of("https://job-boards.greenhouse.io/acme/jobs/123?x=1") == (Board("greenhouse", "acme"), "123")
    assert board_of("https://careers.acme.com/jobs/123") is None
