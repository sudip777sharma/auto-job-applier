"""The user's own GitHub and portfolio site as a source (app/profile/public_pages.py). The person and the projects are made up."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.llm.pick_choice import named_skills, pick_choice
from app.profile import public_pages as pp
from app.profile.models import CandidateFact, FactKey, FactStatus
from app.profile.store import list_items
from app.rag.store import retrieve
from app.storage.repository import load_profile, save_fact

README = """# Shop service
![build](https://img.shields.io/x.svg) [![licence](https://img.shields.io/y.svg)](LICENSE)

A small **order service** that I run at home. See the [guide](https://example.com/guide).

```bash
docker compose up  # needs MongoDB
```

## Tech stack
- Java 21, Spring Boot 3
- Kafka

## Ideas
Maybe move it to Kubernetes one day.

| a | b |
|---|---|
"""


def repo(name, **more):
    return {"name": name, "html_url": f"https://github.com/asha/{name}", "description": None, "fork": False, "private": False, "size": 12, "topics": [], "stargazers_count": 0,
            "pushed_at": "2026-01-01T00:00:00Z", **more}


REPOS = [repo("shop", description="Order service", topics=["event-driven", "postgresql"], pushed_at="2025-01-01T00:00:00Z"), repo("notes-app"), repo("someone-elses", fork=True),
         repo("asha"), repo("empty", size=0)]
LANGUAGES = {"shop": {"Java": 9000, "Dockerfile": 700, "Shell": 100}, "notes-app": {"TypeScript": 500, "HTML": 40}}
SITE = '<a href="https://github.com/asha">code</a> <a class="x" href="https://www.linkedin.com/in/asha-rao/?utm=1">in</a> <a href="/resume.pdf">cv</a>'


@pytest.fixture
def web():
    """GitHub and the portfolio site, with what was asked of them."""
    asked, change = [], {}

    def answer(request: httpx.Request) -> httpx.Response:
        url = str(request.url).split("?")[0]
        asked.append(url)
        if url in change:
            return change[url]
        path = request.url.path
        if request.url.host == "asha.example.io":
            return httpx.Response(200, text=SITE)
        if path == "/users/asha":
            return httpx.Response(200, json={"name": "Asha Rao", "bio": "Backend", "blog": "asha.example.io"})
        if path == "/users/asha/social_accounts":
            return httpx.Response(200, json=[{"provider": "linkedin", "url": "https://www.linkedin.com/in/asha-rao"}])
        if path == "/users/asha/repos":
            return httpx.Response(200, json=REPOS)
        name = path.split("/")[3] if path.startswith("/repos/asha/") else ""
        if path.endswith("/languages"):
            return httpx.Response(200, json=LANGUAGES[name])
        if path.endswith("/readme"):
            return httpx.Response(200, text=README) if name == "shop" else httpx.Response(404, json={})
        raise AssertionError(f"unexpected request: {url}")

    client = httpx.Client(transport=httpx.MockTransport(answer))
    client.asked, client.change = asked, change
    return client


def told(conn, key, value):
    save_fact(conn, CandidateFact(key=key, value=value, status=FactStatus.VERIFIED, source="user:onboarding"))
    conn.commit()


@pytest.mark.parametrize("url, name", [("https://github.com/asha", "asha"), ("https://github.com/asha/shop?tab=readme", "asha"), ("https://github.com/topics/java", None),
                                       ("https://gist.github.com/asha", None), ("https://evil.example/asha", None), ("", None), ("https://github.com/a b", None)])
def test_the_name_in_a_github_link(url, name):
    assert pp.github_user(url) == name


def test_a_readme_becomes_plain_lines():
    text = pp.readme_text(README)
    assert "A small order service that I run at home. See the guide." in text and "Kafka" in text
    assert not any(x in text for x in ("shields.io", "example.com", "docker compose", "|", "**", "#"))
    assert len(pp.readme_text("word " * 5000 + "\nlast line")) <= pp.README_CHARS


def test_what_a_project_is_made_with(web):
    pages = pp.read_github(web, "asha")
    assert [r.name for r in pages.repos] == ["shop", "notes-app"], "no forks, no empty ones, not the profile page; the one that says what it is comes first"
    assert pages.repos[0].skills == ("Java", "Docker", "PostgreSQL", "Spring Boot", "Kafka") and pages.repos[1].skills == ("TypeScript", "HTML")
    assert "Kubernetes" not in pages.repos[0].skills and "MongoDB" not in pages.repos[0].skills, "an idea and a command aren't what it is made with"
    assert pages.links == {FactKey.LINKEDIN_URL: ("https://www.linkedin.com/in/asha-rao", "github:profile"), FactKey.PORTFOLIO_URL: ("https://asha.example.io", "github:profile")}


def test_only_links_of_the_user_are_taken_from_the_site(web):
    assert pp.read_site(web, "https://asha.example.io") == {FactKey.LINKEDIN_URL: ("https://www.linkedin.com/in/asha-rao", "site:asha.example.io"), FactKey.GITHUB_URL: ("https://github.com/asha", "site:asha.example.io")}
    web.change["https://asha.example.io/"] = web.change["https://asha.example.io"] = httpx.Response(200, text='<a href="https://github.com/asha">a</a><a href="https://github.com/react/react">b</a>')
    assert pp.read_site(web, "https://asha.example.io") == {}, "two names: it isn't clear which one is the user"
    web.asked.clear()
    assert pp.read_site(web, "http://127.0.0.1:8000/") == {} == pp.read_site(web, "http://localhost/") and not web.asked


def test_it_goes_where_the_app_looks(pg, web, tmp_path):
    told(pg, FactKey.GITHUB_URL, "https://github.com/asha")
    state = pp.State(tmp_path / "state")
    assert pp.is_due(pg, state)
    last = pp.read_and_keep(pg, state, store_root=tmp_path / "store", embedder=None, http=web)
    assert last["user"] == "asha" and last["problem"] == "" and not pp.is_due(pg, state)
    profile = load_profile(pg)
    assert profile.fillable(FactKey.LINKEDIN_URL).value == "https://www.linkedin.com/in/asha-rao" and profile.fillable(FactKey.LINKEDIN_URL).source == "github:profile"
    items = list_items(pg, "project", usable_only=True)
    assert [(i.title, i.start_date) for i in items] == [("shop", None), ("notes-app", None)], "a project has no dates, so it never counts as years"
    found, _ = retrieve(pg, "order service at home", embedder=None)
    assert found and found[0].document_title == "GitHub: shop" and "Made with Java" in " ".join(e.text for e in found)
    # The next week, one project is gone and another says something new.
    assert pp.is_due(pg, state, now=datetime.now(timezone.utc) + timedelta(days=8))
    web.change["https://api.github.com/users/asha/repos"] = httpx.Response(200, json=[repo("shop", description="Order and stock service")])
    pp.read_and_keep(pg, state, store_root=tmp_path / "store", embedder=None, http=web)
    assert [i.description for i in list_items(pg, "project")] == ["Order and stock service"]
    assert [(r["title"], r["version"]) for r in pg.execute("SELECT title, version FROM documents WHERE NOT archived ORDER BY id").fetchall()] == [("GitHub: shop", 2)]


def test_what_the_user_said_or_removed_wins(pg, web, tmp_path):
    told(pg, FactKey.GITHUB_URL, "https://github.com/asha")
    told(pg, FactKey.LINKEDIN_URL, "https://www.linkedin.com/in/my-own")
    state = pp.State(tmp_path / "state")
    pp.read_and_keep(pg, state, store_root=tmp_path / "store", embedder=None, http=web)
    assert load_profile(pg).fillable(FactKey.LINKEDIN_URL).value == "https://www.linkedin.com/in/my-own"
    shop = next(p for p in pp.projects(pg) if p["title"] == "shop")
    assert pp.forget_project(pg, state, shop["id"]) and not pp.forget_project(pg, state, shop["id"])
    pp.read_and_keep(pg, state, store_root=tmp_path / "store", embedder=None, http=web)
    assert [p["title"] for p in pp.projects(pg)] == ["notes-app"], "forgotten is forgotten, also after the next reading"
    assert not [e for e in retrieve(pg, "order service at home", embedder=None)[0] if e.document_title == "GitHub: shop"]


def test_a_problem_is_said_and_nothing_is_lost(pg, web, tmp_path):
    told(pg, FactKey.GITHUB_URL, "https://github.com/asha")
    state = pp.State(tmp_path / "state")
    pp.read_and_keep(pg, state, store_root=tmp_path / "store", embedder=None, http=web)
    web.change["https://api.github.com/users/asha"] = httpx.Response(403, json={"message": "API rate limit exceeded"})
    last = pp.read_and_keep(pg, state, store_root=tmp_path / "store", embedder=None, http=web)
    assert "later" in last["problem"] and len(pp.projects(pg)) == 2
    told(pg, FactKey.GITHUB_URL, "https://github.com/asha-two")
    web.change["https://api.github.com/users/asha-two"] = httpx.Response(404, json={})
    assert "asha-two" in pp.read_and_keep(pg, state, store_root=tmp_path / "store", embedder=None, http=web)["problem"] and pp.is_due(pg, state)
    offline = httpx.Client(transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("no network"))))
    assert "couldn't reach GitHub" in pp.read_and_keep(pg, state, store_root=tmp_path / "store", embedder=None, http=offline)["problem"]


def test_a_project_answers_what_the_resume_leaves_open(pg, web, tmp_path):
    """Kafka stands only in the GitHub project. It counts for "which have you used", never for paid work or years."""
    told(pg, FactKey.GITHUB_URL, "https://github.com/asha")
    pp.read_and_keep(pg, pp.State(tmp_path / "state"), store_root=tmp_path / "store", embedder=None, http=web)
    items = [i.model_dump(mode="json") for i in list_items(pg, usable_only=True)]
    ask = lambda q, options, **k: pick_choice(pg, None, None, q, options, skills=["Java", "Python"], items=items, **k)  # noqa: E731
    yes = ask("Do you have experience with Java and Kafka?", ["Yes", "No"])
    assert yes.values == ["Yes"] and yes.because == "Java on your resume, Kafka in your GitHub project shop"
    assert ask("Do you have professional experience with Kafka?", ["Yes", "No"]) is None
    several = ask("Which of these technologies have you worked with?", ["Java", "Kafka", "Cassandra"], several=True)
    assert several.values == ["Java", "Kafka"] and "GitHub project shop" in several.because
    assert ask("Which language are you most proficient in?", ["TypeScript", "Java"]).values == ["Java"], "the resume comes first"
    assert named_skills(pg, "Which programming languages have you used?", ["Java", "Python"], items) == "Java, Python, TypeScript"


def test_the_memory_page_shows_and_forgets_projects(env_client_with_github):
    c, ids = env_client_with_github
    data = c.get("/api/memory").json()
    assert [p["title"] for p in data["projects"]] == ["shop"] and data["github"]["user"] == "asha"
    assert next(f for f in data["facts"] if f["key"] == "linkedin_url")["where"] == "From your GitHub"
    assert c.delete(f"/api/memory/projects/{ids['shop']}").json() == {"forgotten": True}
    assert c.get("/api/memory").json()["projects"] == []


@pytest.fixture
def env_client_with_github(pg, web, tmp_path):
    """The API over what was read, with a stand-in for the rest of the app."""
    from fastapi.testclient import TestClient
    from langgraph.checkpoint.memory import InMemorySaver

    from app.api.main import create_app
    from app.api.runtime import Runtime
    from app.config import get_settings
    from tests.conftest import PG_DSN

    told(pg, FactKey.GITHUB_URL, "https://github.com/asha")
    web.change["https://api.github.com/users/asha/repos"] = httpx.Response(200, json=REPOS[:1])
    settings = get_settings()
    pp.read_and_keep(pg, pp.State(settings.state_dir), store_root=tmp_path / "store", embedder=None, http=web)
    schema = pg.execute("SELECT current_schema() AS s").fetchone()["s"]

    async def make_runtime():
        return Runtime(settings, dsn=f"{PG_DSN}?options=-csearch_path%3D{schema},public", mcp_connect=None, llm=None, embedder=None, vision=None, checkpointer=InMemorySaver())

    app = create_app(make_runtime)
    with TestClient(app, base_url="http://127.0.0.1", headers={"X-AJA-Token": app.state.api_token}) as c:
        yield c, {p["title"]: p["id"] for p in pp.projects(pg)}


def test_nothing_is_read_before_the_user_gave_a_link(pg, tmp_path):
    assert not pp.is_due(pg, pp.State(tmp_path)) and json.dumps(pp.State(tmp_path).read()) == "{}"
