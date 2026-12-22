"""Section-aware chunking.

Chunks never cross a section boundary, so a retrieved chunk can be cited as
"Resume v3, Projects, page 1" and the citation is true for all of its text.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.rag.extract import Block


@dataclass(frozen=True, slots=True)
class Chunk:
    ordinal: int
    section: str
    page: int | None
    text: str


def chunk_blocks(blocks: list[Block], *, max_chars: int = 900, overlap_lines: int = 1) -> list[Chunk]:
    chunks: list[Chunk] = []
    current: list[Block] = []

    def flush() -> None:
        body = [b for b in current if not b.is_heading]
        if body:
            text = "\n".join(b.text for b in body)
            chunks.append(Chunk(len(chunks), body[0].section, body[0].page, text))

    for block in blocks:
        if block.is_heading or (current and block.section != current[-1].section):
            flush()
            current = []
            if block.is_heading:
                continue
        size = sum(len(b.text) + 1 for b in current)
        if current and size + len(block.text) > max_chars:
            flush()
            current = current[-overlap_lines:] if overlap_lines else []
            # An overlap line that alone exceeds the budget would repeat forever.
            if sum(len(b.text) for b in current) + len(block.text) > max_chars:
                current = []
        current.append(block)
    flush()
    return chunks
