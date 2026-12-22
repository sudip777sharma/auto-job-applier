"""Mirage as supporting evidence for the browser workflow.

Used only when the accessibility snapshot can't explain the page (an
unlabelled field, a stuck form). Output is compared with the snapshot and
reported to the user; it is never turned into a click.

Mirage's result format is read defensively because this code has not been
run against the installed package yet: any list of items carrying text and an
optional box/score under the "text" or "objects" sections is accepted.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.browser.snapshot import PageSnapshot
from app.forms.classifier import normalize_label

log = logging.getLogger(__name__)
MIN_SCORE = 0.5


@dataclass(frozen=True, slots=True)
class VisualItem:
    kind: str  # "text" or "object"
    text: str
    score: float | None
    bbox: tuple[float, ...] | None


@dataclass
class VisualReport:
    items: list[VisualItem] = field(default_factory=list)
    seconds: float = 0.0
    agreement: float | None = None  # share of confident visual text also present in the snapshot
    only_visual: list[str] = field(default_factory=list)  # confident text the snapshot doesn't have
    error: str | None = None


def _items(raw: Any) -> list[VisualItem]:
    out: list[VisualItem] = []
    if not isinstance(raw, dict):
        return out
    for section, kind in (("text", "text"), ("objects", "object")):
        value = raw.get(section)
        if isinstance(value, dict):
            value = value.get("items") or value.get(section) or []
        if not isinstance(value, list):
            continue
        for item in value[:300]:
            if isinstance(item, str):
                out.append(VisualItem(kind, item[:200], None, None))
            elif isinstance(item, dict):
                # cactus-compute 4.4.0 (measured on the laptop) returns {"string", "bbox", "score"}.
                text = item.get("string") or item.get("text") or item.get("label") or item.get("name") or ""
                score = item.get("score") or item.get("confidence")
                bbox = item.get("bbox") or item.get("box")
                out.append(VisualItem(kind, str(text)[:200], float(score) if isinstance(score, (int, float)) else None,
                                      tuple(float(x) for x in bbox) if isinstance(bbox, (list, tuple)) else None))
    return out


class VisionService:
    def __init__(self, describe: Callable[[str], Any]) -> None:
        self._describe = describe  # e.g. app.vision.mirage.analyze_screenshot (loads the model once)
        self.calls: list[float] = []

    def observe(self, screenshot: Path, snap: PageSnapshot) -> VisualReport:
        started = time.perf_counter()
        report = VisualReport()
        try:
            report.items = _items(self._describe(str(screenshot)))
        except Exception as exc:  # the vision model is optional; never break the workflow
            report.error = f"{type(exc).__name__}: {exc}"[:300]
            log.warning("Mirage failed: %s", report.error)
        report.seconds = time.perf_counter() - started
        self.calls.append(report.seconds)
        page_text = normalize_label(snap.text_content())
        confident = [i for i in report.items if i.kind == "text" and len(i.text) >= 3 and (i.score is None or i.score >= MIN_SCORE)]
        if confident:
            hits = [i for i in confident if normalize_label(i.text) in page_text]
            report.agreement = round(len(hits) / len(confident), 3)
            report.only_visual = sorted({i.text for i in confident if normalize_label(i.text) not in page_text})[:20]
        return report
