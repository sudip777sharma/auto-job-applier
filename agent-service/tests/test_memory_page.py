"""The Memory page: everything remembered can be seen, changed (the old value is kept) and forgotten (nothing is kept)."""

import math

import pytest

from app.profile.known import NAMES, everything
from app.profile.models import CandidateFact, FactKey, FactStatus
from app.profile.recall import MAYBE, SURE, recall
from app.profile.store import approve_answer, change_answer, find_approved_answer, forget_answer
from app.storage import repository as repo
from tests.test_api import client  # noqa: F401  (fixture)


def say(pg, key, value, source="user:while_applying"):
    repo.save_fact(pg, CandidateFact(key=FactKey(key), value=value, status=FactStatus.VERIFIED, source=source))
    pg.commit()


def test_every_fact_has_a_name_people_use():
    assert set(NAMES) == set(FactKey) and len(set(NAMES.values())) == len(NAMES)


def test_changing_keeps_what_it_said_before_and_forgetting_keeps_nothing(pg):
    say(pg, "current_ctc", "6 LPA")
    say(pg, "current_ctc", "6.5 LPA")
    approve_answer(pg, "are you open to night shifts", "No", [], options=["Yes", "No"], company="Acme")
    answer = find_approved_answer(pg, "Are you open to night shifts?")
    assert change_answer(pg, answer["id"], "Yes")
    known = everything(pg)
    [pay] = known["facts"]
    assert (pay["name"], pay["value"], [b["value"] for b in pay["before"]], pay["where"]) == ("Current pay", "6.5 LPA", ["6 LPA"], "You said it on a form")
    [shifts] = known["answers"]
    assert (shifts["answer"], [b["value"] for b in shifts["before"]], shifts["company"]) == ("Yes", ["No"], "Acme")
    assert forget_answer(pg, shifts["id"]) and not everything(pg)["answers"]
    assert pg.execute("SELECT count(*) AS n FROM answer_history").fetchone()["n"] == 0


def test_the_page_changes_and_forgets_over_the_api(client, pg):  # noqa: F811
    say(pg, "notice_period_days", 60)
    say(pg, "gender", "Male")
    assert client.put("/api/memory/facts/notice_period_days", json={"value": "2 months"}).status_code == 200
    assert client.put("/api/memory/facts/notice_period_days", json={"value": "two or three"}).status_code == 422
    assert client.put("/api/memory/facts/email", json={"value": "not an email"}).json()["detail"] == "not an email address"
    facts = {f["name"]: f for f in client.get("/api/memory").json()["facts"]}
    assert facts["Notice period, in days"]["value"] == "60" and facts["Notice period, in days"]["where"] == "You set it here"
    assert facts["Gender"]["personal"] and facts["Gender"]["value"] == "Male"
    assert client.delete("/api/memory/facts/gender").json() == {"forgotten": True}
    assert "Gender" not in {f["name"] for f in client.get("/api/memory").json()["facts"]}
    assert pg.execute("SELECT count(*) AS n FROM candidate_facts WHERE key = 'gender'").fetchone()["n"] == 0
    assert client.put("/api/memory/answers/999", json={"value": "x"}).status_code == 404


def test_the_island_can_open_it(client):  # noqa: F811
    opened = []
    client.app.state.open_in_browser = lambda url: opened.append(url) or True
    assert client.post("/api/open", json={"to": "/?page=memory"}).status_code == 200
    r = client.get(opened[0].split(":8000", 1)[1], follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?page=memory"
    assert client.post("/api/open", json={"to": "/?page=https://elsewhere.example"}).status_code == 422


# ------------------------------------------------------------------ close, but is it the same question?


class Placed:
    """A search model that finds two texts exactly as close as the test says."""

    model = "all-minilm"

    def __init__(self, closeness):
        self.closeness = closeness

    def embed(self, texts):
        return [[1.0, 0.0] if t.startswith("asked") else [self.closeness, math.sqrt(1 - self.closeness**2)] for t in texts]


@pytest.mark.parametrize("closeness, sure, how", [
    (SURE + 0.01, True, "meaning"),            # clearly the same: used, and named on the review
    ((SURE + MAYBE) / 2, False, "alike"),      # close: suggested, the user decides
    (MAYBE - 0.05, None, None),                # not close: asked
])
def test_how_close_decides_between_using_suggesting_and_asking(pg, closeness, sure, how):
    from app.llm import line_search
    from app.workflow.application_graph import _alike, _why_recalled

    line_search._vectors.clear()  # this process remembers a text's numbers
    approve_answer(pg, "remembered thing", "my answer", [])
    found = recall(pg, Placed(closeness), "asked thing")
    assert (found.sure if found else None, found.how if found else None) == (sure, how)
    if sure:
        assert _why_recalled(found, "asked thing", "") == 'Your answer to "remembered thing"'
        kept = pg.execute("SELECT meaning, meaning_of, use_count FROM approved_answers").fetchone()
        assert kept["meaning"] and kept["meaning_of"] == "all-minilm|remembered thing", "worked out once, kept beside the answer"
        assert kept["use_count"] == 1
    elif found:
        assert _alike(found) == 'your answer to "remembered thing"; check that it fits here'
