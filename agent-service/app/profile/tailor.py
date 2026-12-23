"""The user's resume put in order for one job: the same words, the most fitting ones first.

Nothing is written, dropped or reworded. Within each skill row the asked-for skills come first, within each job
or project the lines that say most about this job, and the projects follow the same rule. Jobs keep their dates'
order. The new file is read back and its words are compared with the original's; if a single one is missing or
new, there is no tailored resume and the original is used.

Works for a one-column PDF with text in it. Anything else keeps the original too.
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from app.discovery.facts import skills_in
from app.matching.engine import norm_skill

log = logging.getLogger(__name__)
Kind = Literal["name", "headline", "contact", "section", "text", "row", "entry", "sub", "meta", "bullet"]
_BULLET = re.compile(r"^\s*[\x7f•●▪◦·‣∙\uf0b7*-]\s+")
_FOOTER = re.compile(r"\bpage \d+\b", re.I)
Order = Callable[[list[str], str], list[int]]


class CannotTailor(Exception):
    """Why this resume stays as it is, in words for the log."""


@dataclass(frozen=True, slots=True)
class Run:
    x: float
    text: str
    font: str
    size: float

    @property
    def bold(self) -> bool:
        return "bold" in self.font.lower()

    @property
    def italic(self) -> bool:
        return any(w in self.font.lower() for w in ("oblique", "italic"))


@dataclass(slots=True)
class Item:
    kind: Kind
    text: str
    right: str = ""  # an entry's dates, at the right edge
    label: str = ""  # a skill row's name


@dataclass(slots=True)
class Resume:
    head: list[Item]
    sections: list[tuple[str, list[Item]]]
    links: dict[str, str] = field(default_factory=dict)  # shown word -> address
    footer: str = ""
    pages: int = 1


# ------------------------------------------------------------------------------- reading


def _lines(page) -> list[tuple[float, list[Run]]]:
    """The page's text lines from top to bottom: (height, runs from left to right)."""
    runs: list[tuple[float, Run]] = []

    def visit(text, cm, tm, font, size) -> None:
        if text and text.strip():
            y = tm[5] * cm[3] + cm[5]
            runs.append((round(y, 1), Run(tm[4] * cm[0] + cm[4], text.replace("\n", ""), str((font or {}).get("/BaseFont", "")), round(float(size or 0), 1))))

    page.extract_text(visitor_text=visit)
    rows: list[tuple[float, list[Run]]] = []
    for y, run in sorted(runs, key=lambda r: (-r[0], r[1].x)):
        if rows and abs(rows[-1][0] - y) < 1.5:
            rows[-1][1].append(run)
        else:
            rows.append((y, [run]))
    return [(y, sorted(rs, key=lambda r: r.x)) for y, rs in rows]


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def read(path: Path) -> Resume:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    links: dict[str, str] = {}
    lines: list[tuple[float, list[Run]]] = []
    footer = ""
    for page in reader.pages:
        width = float(page.mediabox.width)
        rows = _lines(page)
        if any(b.x > width * 0.45 and b.x - a.x > 60 and len(rs) > 2 for _, rs in rows for a, b in zip(rs, rs[1:]) if a.x > width * 0.6):
            raise CannotTailor("more than one column")
        low = [i for i, (y, rs) in enumerate(rows) if y < 45 and _FOOTER.search(" ".join(r.text for r in rs))]
        for i in low:
            footer = _clean(rows[i][1][0].text)
        lines += [row for i, row in enumerate(rows) if i not in low]
        for a in page.get("/Annots") or []:
            a = a.get_object()
            uri = (a.get("/A") or {}).get("/URI")
            if uri:
                links[str(uri)] = str(uri)
    if not lines:
        raise CannotTailor("no text in the file")
    return _structure(lines, links, footer, len(reader.pages))


def _structure(lines: list[tuple[float, list[Run]]], links: dict[str, str], footer: str, pages: int) -> Resume:
    biggest = max(r.size for _, rs in lines for r in rs)
    head: list[Item] = []
    sections: list[tuple[str, list[Item]]] = []
    for _, runs in lines:
        text = _clean(" ".join(r.text for r in runs))
        first = runs[0]
        if first.bold and len(runs) == 1 and len(text) > 3 and text.upper() == text and re.search(r"[A-Z]{3}", text) and first.size < biggest:
            sections.append((text, []))
            continue
        if not sections:
            head.append(Item("name" if first.size == biggest else "headline" if first.bold else "contact", text))
            continue
        items = sections[-1][1]
        if _BULLET.match(first.text) or first.text.strip() in {"\x7f", "•"}:
            items.append(Item("bullet", _clean(_BULLET.sub("", " ".join(r.text for r in runs)))))
        elif first.bold and len(runs) > 1 and first.text.strip().endswith(":") and not runs[1].bold:
            items.append(Item("row", _clean(" ".join(r.text for r in runs[1:])), label=first.text.strip()))
        elif first.bold and len(runs) == 2 and runs[1].x > 250:
            items.append(Item("entry", _clean(first.text), right=_clean(runs[1].text)))
        elif first.bold:
            items.append(Item("sub", text))
        elif first.italic:
            items.append(Item("meta", text))
        elif items and items[-1].kind in {"bullet", "row", "text"}:
            items[-1].text = f"{items[-1].text} {text}"  # the line before it, carried on
        else:
            items.append(Item("text", text))
    if not head or not any(i.kind == "bullet" for _, items in sections for i in items):
        raise CannotTailor("its layout isn't one this understands")
    return Resume(head, sections, links, footer, pages)


# ------------------------------------------------------------------------------- ordering


def _row_order(text: str, wanted: set[str]) -> str:
    parts = [p.strip() for p in text.split(",")]
    if len(parts) < 2 or any(len(p) > 45 for p in parts):
        return text
    asked = [p for p in parts if {norm_skill(p)} & wanted or {norm_skill(s) for s in skills_in(p)} & wanted]
    return ", ".join([*asked, *(p for p in parts if p not in asked)])


def put_in_order(resume: Resume, *, title: str, skills: list[str], order: Order) -> Resume:
    """The same resume with the parts that fit this job first. ``order`` ranks lines against the job."""
    target = f"{title}. {', '.join(skills)}"
    wanted = {norm_skill(part) for s in skills for part in s.split(" or ")}
    out: list[tuple[str, list[Item]]] = []
    for name, items in resume.sections:
        groups: list[list[Item]] = [[]]  # each entry with all that is under it
        for item in items:
            if item.kind == "entry":
                groups.append([])
            groups[-1].append(replace(item))
        for group in groups:
            i = 0
            while i < len(group):
                j = i
                while j < len(group) and group[j].kind == group[i].kind:
                    j += 1
                block = group[i:j]
                if group[i].kind == "bullet" and any(g.kind in {"entry", "sub", "meta"} for g in group):
                    group[i:j] = [block[k] for k in order([b.text for b in block], target)]
                elif group[i].kind == "row":
                    group[i:j] = [replace(b, text=_row_order(b.text, wanted)) for b in block]
                i = j
        first, *entries = groups
        if re.search(r"\bprojects?\b", name, re.I) and len(entries) > 1:
            entries = [entries[k] for k in order([" ".join(i.text for i in e) for e in entries], target)]
        out.append((name, [*first, *(i for e in entries for i in e)]))
    return replace_sections(resume, out)


def replace_sections(resume: Resume, sections: list[tuple[str, list[Item]]]) -> Resume:
    return Resume(resume.head, sections, resume.links, resume.footer, resume.pages)


# ------------------------------------------------------------------------------- writing


def write(resume: Resume) -> bytes:
    """A4, one column, the fonts every PDF reader has: easy for a hiring system to read."""
    from reportlab.lib.colors import HexColor
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import BaseDocTemplate, Frame, HRFlowable, KeepTogether, PageTemplate, Paragraph, Table, TableStyle

    navy, blue, ink, grey, rule = (HexColor(c) for c in ("#14263d", "#176b9a", "#1f2937", "#536273", "#cbd5e1"))
    base = ParagraphStyle("base", fontName="Helvetica", fontSize=7.9, leading=9.7, textColor=ink)
    style = {
        "name": ParagraphStyle("n", base, fontName="Helvetica-Bold", fontSize=21, leading=25, alignment=TA_CENTER, textColor=navy),
        "headline": ParagraphStyle("h", base, fontName="Helvetica-Bold", fontSize=9.3, leading=12, alignment=TA_CENTER, textColor=blue),
        "contact": ParagraphStyle("c", base, fontSize=8, leading=11, alignment=TA_CENTER, textColor=grey, spaceAfter=5),
        "section": ParagraphStyle("s", base, fontName="Helvetica-Bold", fontSize=9.4, leading=12, textColor=navy, leftIndent=6, spaceBefore=8, spaceAfter=1),
        "text": ParagraphStyle("t", base, fontSize=8.1, leading=10.1, leftIndent=6, rightIndent=6),
        "row": ParagraphStyle("r", base, leading=9.6, leftIndent=6, rightIndent=6, spaceAfter=1.8),
        "entry": ParagraphStyle("e", base, fontName="Helvetica-Bold", fontSize=8.5, leading=10.6, textColor=navy),
        "right": ParagraphStyle("er", base, fontName="Helvetica-Bold", fontSize=8.5, leading=10.6, textColor=blue, alignment=2),
        "sub": ParagraphStyle("sb", base, fontName="Helvetica-Bold", fontSize=8.1, leading=10.4, textColor=blue, leftIndent=6, spaceBefore=2.4, spaceAfter=0.8),
        "meta": ParagraphStyle("m", base, fontName="Helvetica-Oblique", fontSize=7.8, leading=9.6, textColor=grey, leftIndent=6),
        "bullet": ParagraphStyle("b", base, leftIndent=17, bulletIndent=9, bulletFontSize=7.9, rightIndent=4, spaceAfter=1.7),
    }
    esc = lambda t: t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")  # noqa: E731

    def linked(text: str) -> str:
        out = esc(text)
        for uri in resume.links.values():
            for word in ("GitHub", "LinkedIn", "Portfolio", "Website"):
                if word.lower() in uri.lower() or (word in {"Portfolio", "Website"} and "github.io" in uri):
                    out = re.sub(rf"\b{word}\b", f'<a href="{esc(uri)}" color="#176b9a">{word}</a>', out, count=1)
        return out

    width = A4[0] - 96.4
    flow: list = [Paragraph(linked(i.text), style[i.kind]) for i in resume.head]
    flow.append(HRFlowable(width="98%", thickness=1.15, color=navy, spaceBefore=0, spaceAfter=2))
    for name, items in resume.sections:
        title = [Paragraph(esc(name), style["section"]), HRFlowable(width="98%", thickness=0.45, color=rule, spaceBefore=1, spaceAfter=4)]
        body: list = []
        for i in items:
            if i.kind == "entry":
                body.append(Table([[Paragraph(esc(i.text), style["entry"]), Paragraph(esc(i.right), style["right"])]], colWidths=[width * 0.7, width * 0.3],
                                  style=TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                                    ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)])))
            elif i.kind == "bullet":
                body.append(Paragraph(esc(i.text), style["bullet"], bulletText="\u2022"))
            elif i.kind == "row":
                body.append(Paragraph(f"<b>{esc(i.label)}</b> {esc(i.text)}", style["row"]))
            else:
                body.append(Paragraph(esc(i.text), style[i.kind]))
        flow += [KeepTogether([*title, *body[:3]]), *body[3:]]

    def foot(canvas, doc) -> None:
        canvas.setStrokeColor(rule)
        canvas.setLineWidth(0.4)
        canvas.line(48.2, 36.9, A4[0] - 48.2, 36.9)
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(grey)
        canvas.drawString(48.2, 24.1, resume.footer)
        canvas.drawRightString(A4[0] - 48.2, 24.1, f"Page {doc.page}")

    out = io.BytesIO()
    author = next((i.text for i in resume.head if i.kind == "name"), "")
    doc = BaseDocTemplate(out, pagesize=A4, title=f"{author} - Resume", author=author, invariant=1)
    frame = Frame(48.2, 40, width, A4[1] - 40 - 36, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc.addPageTemplates([PageTemplate(id="p", frames=[frame], onPage=foot if resume.footer else lambda *_: None)])
    doc.build(flow)
    return out.getvalue()


def words(path: Path | io.BytesIO) -> Counter:
    """Every word in the file and how often, without the page footers and the bullets' dots."""
    from pypdf import PdfReader

    out: Counter = Counter()
    for page in PdfReader(path).pages:
        for y, runs in _lines(page):
            text = " ".join(r.text for r in runs)
            if y < 45 and _FOOTER.search(text):
                continue
            out.update(w for w in re.findall(r"[^\s,]+", text) if re.search(r"\w", w))
    return out


def tailor(original: Path, *, title: str, skills: list[str], order: Order, folder: Path) -> Path | None:
    """The file to attach for this job, or None when the original should go as it is."""
    if original.suffix.lower() != ".pdf" or not (title or skills):
        return None
    try:
        resume = read(original)
        ordered = put_in_order(resume, title=title, skills=skills, order=order)
        data = write(ordered)
        if (had := words(original)) != (has := words(io.BytesIO(data))):
            raise CannotTailor(f"words differ: missing {list((had - has).items())[:6]}, new {list((has - had).items())[:6]}")
        from pypdf import PdfReader

        if len(PdfReader(io.BytesIO(data)).pages) > resume.pages:
            raise CannotTailor("it would take more pages")
    except CannotTailor as exc:
        log.info("the resume stays as it is: %s", exc)
        return None
    except Exception as exc:  # a file this can't read must never stop an application
        log.warning("the resume stays as it is: %s: %s", type(exc).__name__, exc)
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"{hashlib.sha256(data).hexdigest()[:32]}.pdf"
    if not out.exists():
        out.write_bytes(data)
    return out
