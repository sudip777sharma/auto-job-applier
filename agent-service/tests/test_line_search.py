"""Picking resume lines with the search model, and asking the big model only when that isn't sure."""

import re
import zlib

from app.llm import resume_answers
from app.llm.line_search import pick_by_search, topic_of

LINES = [
    {"id": 1, "text": "Developed RESTful APIs in Java and Spring Boot for order workflows", "section": "Experience: Acme"},
    {"id": 2, "text": "Wrote unit tests with JUnit for payment rules", "section": "Experience: Acme"},
    {"id": 3, "text": "Worked on Java services", "section": "Experience: Acme"},
    {"id": 4, "text": "Built a React dashboard for weekly plans", "section": "Projects"},
]


class Words:
    """Stands in for the search model: two texts are as close as the words they share."""

    model = "words"

    def __init__(self):
        self.asked = 0

    def embed(self, texts):
        self.asked += len(texts)
        out = []
        for t in texts:
            v = [0.0] * 512
            for w in re.findall(r"[a-z]+", t.lower()):
                v[zlib.crc32(w[:6].encode()) % 512] += 1.0
            out.append(v)
        return out


def test_the_line_about_the_topic_is_picked_first():
    p = pick_by_search(Words(), LINES, "Tell us about your experience with Java and Spring Boot APIs", question=True)
    assert p.lines[0]["id"] == 1 and p.sure
    assert pick_by_search(Words(), LINES, "Describe a dashboard you built with React", question=True).lines[0]["id"] == 4


def test_a_question_the_resume_says_nothing_about_gets_no_line():
    p = pick_by_search(Words(), LINES, "Favourite holiday destination?", question=True)
    assert p.lines == [] and p.sure
    assert pick_by_search(Words(), [], "Java?", question=True).lines == []


def test_lines_are_measured_once():
    w = Words()
    w.model = "words-once"
    pick_by_search(w, LINES, "Java APIs", question=True)
    first = w.asked
    pick_by_search(w, LINES, "React dashboards", question=True)
    assert w.asked == first + 1, "only the new question is measured"


def test_how_people_ask_is_taken_off_before_comparing():
    assert topic_of("Please describe your experience with Kafka.") == "Kafka"
    assert topic_of("Tell us about a time when you mentored someone").endswith("mentored someone")


def test_the_big_model_is_asked_only_when_the_search_is_not_sure(monkeypatch):
    asked = []
    monkeypatch.setattr(resume_answers, "pick_lines", lambda llm, lines, target, *, question: asked.append(target) or [lines[1]])
    llm, w = object(), Words()
    sure = resume_answers.choose_lines(llm, w, LINES, "Your experience with Java and Spring Boot APIs?", question=True)
    assert sure[0]["id"] == 1 and asked == []
    unsure = resume_answers.choose_lines(llm, w, LINES, "Tell us about payment gateways, invoices, refunds, ledgers, settlement and banking",
                                         question=True)
    assert unsure == [LINES[1]] and len(asked) == 1


def test_without_the_search_model_the_big_model_picks(monkeypatch):
    from app.rag.embed import EmbeddingUnavailable

    class Down:
        model = "down"

        def embed(self, texts):
            raise EmbeddingUnavailable("not running")

    monkeypatch.setattr(resume_answers, "pick_lines", lambda *a, **k: [LINES[0]])
    assert resume_answers.choose_lines(object(), Down(), LINES, "Java?", question=True) == [LINES[0]]
    assert resume_answers.choose_lines(None, Down(), LINES, "Java?", question=True) == []
