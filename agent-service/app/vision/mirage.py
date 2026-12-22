"""Mirage (Cactus Compute) screenshot analysis.

Mirage output is supplementary evidence, never ground truth: a bounding box
or OCR string from it must be matched against the DOM/accessibility snapshot
before anything is clicked. Public reviews report flickering labels and OCR
words that aren't in the image, so treat low-score detections as noise.

Optional: ``pip install -r requirements-vision.txt`` (cactus-compute 4.4.0, the
version run on the laptop). The PyPI package named ``cactus`` is an unrelated
static-site generator; ``cactus.Mirage`` is checked before the import is trusted.
Telemetry is switched off (CACTUS_TELEMETRY=0) before the package loads.
"""

from __future__ import annotations

import argparse
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any


def disable_telemetry() -> None:
    """Call before importing cactus: screenshots of application forms stay on this computer."""
    os.environ["CACTUS_TELEMETRY"] = "0"


@lru_cache(maxsize=1)
def get_mirage() -> Any:
    """Load the model once per process; loading per screenshot wastes seconds."""
    disable_telemetry()
    from cactus import Mirage  # imported lazily so the service starts without it

    return Mirage()


def analyze_screenshot(image_path: str | Path) -> dict:
    path = Path(image_path).resolve(strict=True)
    if not path.is_file():
        raise FileNotFoundError(f"Screenshot not found: {path}")
    return get_mirage().describe(str(path), sections=["objects", "text"], fields=["bbox", "score"])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("image", help="Path to screenshot")
    args = parser.parse_args()
    print(json.dumps(analyze_screenshot(args.image), indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
