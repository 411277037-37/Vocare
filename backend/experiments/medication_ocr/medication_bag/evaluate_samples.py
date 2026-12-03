"""Validate and score OCR output against the generated single-column fixtures."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image


def edit_distance(reference: str, prediction: str) -> int:
    previous = list(range(len(prediction) + 1))
    for index, expected in enumerate(reference, 1):
        row = [index]
        for column, actual in enumerate(prediction, 1):
            row.append(min(row[-1] + 1, previous[column] + 1,
                           previous[column - 1] + (expected != actual)))
        previous = row
    return previous[-1]


def vertical_center(points) -> float:
    return sum(y for _, y in points) / len(points)


def evaluate(sample_dir: Path, result_file: Path) -> list:
    labels = {}
    for row in (sample_dir / "det_labels.txt").read_text(encoding="utf-8").splitlines():
        name, annotation = row.split("\t", 1)
        labels[name] = json.loads(annotation)

    results = json.loads(result_file.read_text(encoding="utf-8"))["images"]
    if sorted(image["image"] for image in results) != sorted(labels):
        raise ValueError("OCR output must have exactly one result per fixture")

    summary = []
    for result in results:
        name = result["image"]
        with Image.open(sample_dir / name) as image:
            width, height = image.size
        lines = result["lines"]
        for line in lines:
            points = line["polygon"]
            if (not 0 <= line["confidence"] <= 1 or len(points) != 4
                    or not all(0 <= x < width and 0 <= y < height for x, y in points)):
                raise ValueError(f"Invalid position or confidence in {name}")

        # These fixtures have one column. Multi-column labels need geometric matching.
        expected = [box["transcription"] for box in labels[name]]
        actual = [line["text"] for line in sorted(lines, key=lambda line: vertical_center(line["polygon"]))]
        reference = "\n".join(expected)
        edits = edit_distance(reference, "\n".join(actual))
        summary.append({
            "image": name,
            "expected_lines": len(expected),
            "detected_lines": len(actual),
            "exact_lines_in_order": sum(a == b for a, b in zip(expected, actual)),
            "raw_edit_distance": edits,
            "reference_characters_including_line_breaks": len(reference),
            "raw_cer": round(edits / len(reference), 4),
            "inference_seconds": result["inference_seconds"],
        })
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample_dir", type=Path)
    parser.add_argument("result_file", type=Path)
    args = parser.parse_args()
    print(json.dumps(evaluate(args.sample_dir, args.result_file), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
