"""Synthetic candidate documents. Fictional person, fictional employers."""

from __future__ import annotations

from pathlib import Path

RESUME_LINES = [
    "DEMO CANDIDATE",
    "SUMMARY",
    "Backend developer with 2 years of experience building Java Spring Boot microservices.",
    "EXPERIENCE",
    "Software Engineer, Example Telecom Services, Aug 2024 - Present",
    "Built REST APIs in Spring Boot for an order management system.",
    "Migrated four services from Java 8 to Java 17 and fixed production defects.",
    "PROJECTS",
    "InterviewPrep: a React and Node.js app for mock interviews with 300 users.",
    "Payments Ledger: Spring Boot service with PostgreSQL and Kafka events.",
    "SKILLS",
    "Java, Spring Boot, PostgreSQL, Kafka, React, Docker",
    "EDUCATION",
    "B.Tech, Electronics and Telecommunication, 2023",
]


def write_pdf(path: Path, lines: list[str]) -> Path:
    """Minimal single-page PDF with real text objects (no external libraries)."""
    ops = ["BT", "/F1 11 Tf", "14 TL", "50 780 Td"]
    for line in lines:
        safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops.append(f"({safe}) Tj T*")
    ops.append("ET")
    stream = "\n".join(ops).encode("latin-1")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(bytes(out))
    return path


def write_docx(path: Path, lines: list[str]) -> Path:
    from docx import Document

    doc = Document()
    for line in lines:
        if line.isupper() and len(line.split()) <= 3:
            doc.add_heading(line.title(), level=1)
        else:
            doc.add_paragraph(line)
    doc.save(str(path))
    return path
