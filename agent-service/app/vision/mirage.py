import argparse
import json
from pathlib import Path

from cactus import Mirage


def analyze_screenshot(image_path: str) -> dict:

    path = Path(image_path).resolve()

    if not path.exists():
        raise FileNotFoundError(
            f"Screenshot not found: {path}"
        )

    vision = Mirage()

    result = vision.describe(
        str(path),
        sections=["objects", "text"],
        fields=["bbox", "score"],
    )

    return result


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "image",
        help="Path to screenshot"
    )

    args = parser.parse_args()

    result = analyze_screenshot(args.image)

    print(json.dumps(
        result,
        indent=2,
        ensure_ascii=False,
        default=str
    ))


if __name__ == "__main__":
    main()
