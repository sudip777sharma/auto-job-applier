"""School, degree and field of study for a form's short labels, from the education entry of the user's own profile."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from app.forms.topics import one_thing


def education_answer(items: list[Mapping[str, Any]], question: str) -> str | None:
    """"University" -> "Veer Surendra Sai University of Technology", or None when the question or the entry isn't clear."""
    asked = one_thing(question)
    studied = [i for i in items if i.get("kind") == "education"]
    if asked is None or not studied:
        return None
    last = max(studied, key=lambda i: str(i.get("end_date") or i.get("start_date") or ""))
    title = re.sub(r"\s+", " ", str(last.get("title") or "")).strip()
    degree, _, field = (x.strip() for x in re.sub(r"\s+(?:in|[-–—])\s+", ", ", title, count=1).partition(","))
    if asked == "school":
        return re.sub(r"\s*\([^)]*\)", "", str(last.get("organization") or "")).split(",")[0].strip() or None
    return (degree if asked == "degree" else field) or None
