"""Text extraction and section detection for candidate documents."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from app.core.errors import AgentError

SUPPORTED = {".pdf": "application/pdf", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             ".txt": "text/plain", ".md": "text/markdown"}

# Headings commonly used in resumes and project write-ups.
_KNOWN_HEADINGS = re.compile(
    r"^(summary|profile|objective|about me|experience|work experience|professional experience|employment|"
    r"projects?|personal projects|skills|technical skills|core skills|education|certifications?|achievements|"
    r"awards|publications|languages|interests|responsibilities|contact)\s*:?$",
    re.IGNORECASE,
)


class ExtractionError(AgentError):
    code = "extraction_error"


@dataclass(frozen=True, slots=True)
class Block:
    text: str
    page: int | None
    section: str
    is_heading: bool = False


def is_heading(line: str) -> bool:
    s = line.strip()
    if not s or len(s) > 60:
        return False
    if _KNOWN_HEADINGS.match(s):
        return True
    letters = [c for c in s if c.isalpha()]
    return len(letters) >= 4 and all(c.isupper() for c in letters) and len(s.split()) <= 5


def extract_blocks(path: Path) -> list[Block]:
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED:
        raise ExtractionError(f"Unsupported document type {suffix}", detail={"path": path.name})
    if suffix == ".pdf":
        pages = _pdf_pages(path)
    elif suffix == ".docx":
        return _docx_blocks(path)
    else:
        pages = [(None, path.read_text(encoding="utf-8", errors="replace"))]

    blocks: list[Block] = []
    section = ""
    for page_no, text in pages:
        for line in text.splitlines():
            stripped = line.strip(" \t•·-*")
            if not stripped:
                continue
            if is_heading(stripped):
                section = stripped.rstrip(":").title()
                blocks.append(Block(stripped, page_no, section, is_heading=True))
            else:
                blocks.append(Block(stripped, page_no, section))
    if not any(not b.is_heading for b in blocks):
        raise ExtractionError("No extractable text (scanned PDF without OCR?)", detail={"path": path.name})
    return blocks


def _pdf_pages(path: Path) -> list[tuple[int, str]]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            raise ExtractionError("Encrypted PDF", detail={"path": path.name})
        return [(i + 1, page.extract_text() or "") for i, page in enumerate(reader.pages)]
    except ExtractionError:
        raise
    except Exception as exc:  # pypdf raises many types on malformed files
        raise ExtractionError(f"Could not read PDF: {exc}", detail={"path": path.name}) from exc


def _docx_blocks(path: Path) -> list[Block]:
    from docx import Document

    try:
        doc = Document(str(path))
    except Exception as exc:
        raise ExtractionError(f"Could not read DOCX: {exc}", detail={"path": path.name}) from exc
    blocks: list[Block] = []
    section = ""
    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style = (para.style.name or "").lower() if para.style is not None else ""
        if style.startswith("heading") or style == "title" or is_heading(text):
            section = text.rstrip(":").title()
            blocks.append(Block(text, None, section, is_heading=True))
        else:
            blocks.append(Block(text.strip(" •·-*"), None, section))
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                blocks.append(Block(" | ".join(cells), None, section))
    if not any(not b.is_heading for b in blocks):
        raise ExtractionError("Document has no text", detail={"path": path.name})
    return blocks
