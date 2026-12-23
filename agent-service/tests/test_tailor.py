"""The resume put in order for one job: the same words, the most fitting ones first (app/profile/tailor.py). Made-up person."""

import io

import pytest
from pypdf import PdfReader

from app.profile import tailor as t
from app.profile.tailor import Item, Resume

PERSON = Resume(
    head=[Item("name", "Demo Candidate"), Item("headline", "Backend Engineer | Java & Python"),
          Item("contact", "+91 9000000001 | demo@example.com | Pune, India | GitHub")],
    sections=[
        ("SUMMARY", [Item("text", "Backend engineer with two years of work on Java services, data pipelines and small web pages for shops.")]),
        ("SKILLS", [Item("row", "Python, Go, Java, C++", label="Languages:"), Item("row", "MongoDB, MySQL, Redis", label="Data:")]),
        ("EXPERIENCE", [
            Item("entry", "Engineer | Acme", right="August 2024 – Present"), Item("meta", "India"), Item("sub", "Shop — Orders & Payments"),
            Item("bullet", "Wrote release notes and kept the team's wiki tidy for new people who joined the group during the year, with examples."),
            Item("bullet", "Built REST APIs with Java and Spring Boot for orders."),
            Item("entry", "Trainee | Beta", right="May 2023 – July 2024"),
            Item("bullet", "Helped with tickets."), Item("bullet", "Tuned MySQL queries."),
        ]),
        ("PROJECTS", [
            Item("entry", "Game — Pixel Jump", right="2022"), Item("bullet", "Drew sprites & sounds <by hand>."),
            Item("entry", "Ledger — Java Service", right="2021"), Item("bullet", "Stored payments in MySQL with Java."),
        ]),
    ],
    links={"https://github.com/demo": "https://github.com/demo"}, footer="Demo Candidate | Resume")


def by_words(texts, target):
    want = set(target.lower().replace(",", " ").replace(".", " ").split())
    return sorted(range(len(texts)), key=lambda i: (-len(want & set(texts[i].lower().replace(".", " ").split())), i))


@pytest.fixture
def original(tmp_path):
    path = tmp_path / "Demo Resume.pdf"
    path.write_bytes(t.write(PERSON))
    return path


def text_of(path):
    return "\n".join(p.extract_text() for p in PdfReader(path).pages)


def test_reading_gives_the_same_structure_back(original):
    r = t.read(original)
    assert [n for n, _ in r.sections] == ["SUMMARY", "SKILLS", "EXPERIENCE", "PROJECTS"]
    assert [(i.kind, i.text, i.right) for i in r.sections[2][1]] == [(i.kind, i.text, i.right) for i in PERSON.sections[2][1]]
    assert r.sections[1][1][0].label == "Languages:" and r.footer == "Demo Candidate | Resume"


def test_what_fits_comes_first_and_nothing_else_changes(original, tmp_path):
    out = t.tailor(original, title="Java Developer", skills=["Java", "Spring Boot", "MySQL"], order=by_words, folder=tmp_path / "o")
    assert out is not None and t.words(out) == t.words(original)
    text = text_of(out)
    assert "Languages: Java, Python, Go, C++" in text and "Data: MySQL, MongoDB, Redis" in text
    assert text.index("Built REST APIs") < text.index("Wrote release notes")
    assert text.index("Tuned MySQL") < text.index("Helped with tickets")
    assert text.index("Engineer | Acme") < text.index("Trainee | Beta"), "jobs stay in the order of their dates"
    assert text.index("Ledger") < text.index("Pixel Jump")
    links = [a.get_object()["/A"]["/URI"] for p in PdfReader(out).pages for a in p.get("/Annots") or []]
    assert links == ["https://github.com/demo"]
    assert original.read_bytes() == t.write(PERSON), "the original is never touched"
    again = t.tailor(original, title="Java Developer", skills=["Java", "Spring Boot", "MySQL"], order=by_words, folder=tmp_path / "o")
    assert again == out, "the same job gives the same file"


def test_a_lost_or_new_word_means_the_original_is_used(original, tmp_path, monkeypatch):
    real = t.put_in_order

    def drops_a_line(resume, **k):
        r = real(resume, **k)
        r.sections[2][1].pop()
        return r

    monkeypatch.setattr(t, "put_in_order", drops_a_line)
    assert t.tailor(original, title="Java", skills=["Java"], order=by_words, folder=tmp_path) is None

    def adds_a_word(resume, **k):
        r = real(resume, **k)
        r.sections[1][1][0].text += ", Kafka"
        return r

    monkeypatch.setattr(t, "put_in_order", adds_a_word)
    assert t.tailor(original, title="Java", skills=["Java"], order=by_words, folder=tmp_path) is None


def test_a_file_it_cannot_read_stays_as_it_is(tmp_path):
    broken, plain = tmp_path / "a.pdf", tmp_path / "b.docx"
    broken.write_bytes(b"%PDF-1.4\n%%EOF\n")
    plain.write_bytes(b"x")
    for path in (broken, plain):
        assert t.tailor(path, title="Java", skills=["Java"], order=by_words, folder=tmp_path) is None


def test_two_columns_stay_as_they_are(tmp_path):
    from reportlab.pdfgen.canvas import Canvas

    out = io.BytesIO()
    c = Canvas(out)
    c.setFont("Helvetica-Bold", 20)
    c.drawString(60, 780, "Demo Candidate")
    c.setFont("Helvetica", 9)
    for i in range(12):
        c.drawString(60, 740 - 14 * i, f"left line {i} about work")
        c.drawString(320, 740 - 14 * i, f"right line {i} about skills")
    c.save()
    path = tmp_path / "two.pdf"
    path.write_bytes(out.getvalue())
    assert t.tailor(path, title="Java", skills=["Java"], order=by_words, folder=tmp_path) is None


# ------------------------------------------------------------------------------- in the app

from tests.fakes import El  # noqa: E402
from tests.test_autopilot import env, wait_phase  # noqa: E402,F401
from tests.test_find import JOBS, feed, form, ready  # noqa: E402,F401
from tests.test_workflow_product import *  # noqa: E402,F401,F403  (fixtures)


def _with_upload(job):
    """A form that shows the attached file's name, as the big boards do."""
    page = form(job, extra=[El("button", "Resume/CV", "e5")])
    page.inventory = [{"tag": "input", "type": "file", "id": "r", "name": "resume", "autocomplete": "", "label": "Resume/CV", "role": "button",
                       "required": True, "disabled": False, "accept": ".pdf", "files": []}]
    return page


def test_the_ordered_resume_can_be_read_first_is_attached_and_can_be_switched_off(env, feed):  # noqa: F811
    with env[0](_with_upload(JOBS[0])) as c:
        ready(c, env)
        data = t.write(PERSON)
        assert c.post("/api/documents", files={"file": ("Demo Resume.pdf", data, "application/pdf")},
                      data={"kind": "resume", "title": "Backend resume"}).status_code == 200
        docs = [d for d in c.get("/api/documents").json() if d["original_name"] == "cv.pdf"]
        assert c.post(f"/api/documents/{docs[0]['id']}/archive").status_code == 200
        c.mcp.pages.update({JOBS[0].url: _with_upload(JOBS[0])})
        c.post("/api/auto/find")
        s = wait_phase(c, "found")
        assert s["found"]["tailor"] is True
        job = next(j["id"] for j in s["found"]["jobs"] if j["company"] == "Acme")

        opened = []
        c.app.state.open_in_browser = lambda url: opened.append(url) or True
        assert c.post("/api/open", json={"to": f"/api/jobs/{job}/resume"}).json() == {"opened": True}
        assert opened[0].startswith("http://127.0.0.1:") and f"to=/api/jobs/{job}/resume" in opened[0]
        for elsewhere in ("https://evil.example", "//evil.example", "/api/applications", "/api/jobs/1/resume/../../x"):
            assert c.post("/api/open", json={"to": elsewhere}).status_code == 422, elsewhere
        seen = c.get(f"/api/jobs/{job}/resume")
        assert seen.status_code == 200 and seen.headers["content-type"] == "application/pdf" and "inline" in seen.headers["content-disposition"]
        first = "".join(p.extract_text() for p in PdfReader(io.BytesIO(seen.content)).pages)
        assert first.index("Built REST APIs") < first.index("Wrote release notes")

        c.post("/api/auto/fill", json={"jobs": [job]})
        s = wait_phase(c, "review", "ask", "failed", "done")
        assert s["phase"] == "review", (s["message"], s["interrupt"] and s["interrupt"].get("questions"))
        assert s["interrupt"]["resume"]["ordered"] is True and s["interrupt"]["resume"]["file"] == "Demo Resume.pdf"
        attached = c.get(f"/api/applications/{s['interrupt']['task_id']}/resume")
        assert attached.content == seen.content, "what was shown is what was attached"
        c.post("/api/auto/skip", json={})

        c.put("/api/preferences/tailor_resume", json={"value": False})
        assert c.get(f"/api/jobs/{job}/resume").content == data, "switched off: the original as it is"
        assert c.get("/api/applications/" + "0" * 32 + "/resume").status_code == 404
