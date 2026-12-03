"""Evaluate field extraction against make_field_samples.py ground truth."""
from __future__ import annotations

import argparse
from itertools import zip_longest
import json
from pathlib import Path
import unicodedata

from backend.experiments.medication_ocr.medication_bag.extract_fields import FIELDS


def normalize(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


def evaluate(results: dict, expected: dict) -> dict:
    images = {image["image"]: image for image in results["images"]}
    if set(images) != set(expected) or len(images) != len(results["images"]):
        raise ValueError("Result images do not match the ground truth")
    counts = dict(expected_medications=0, output_medications=0, expected_values=0,
                  emitted_values=0, exact_values=0, normalized_values=0,
                  normalized_top_candidates=0, expected_abstentions=0, correct_abstentions=0)
    discrepancies = []
    for name, expected_rows in expected.items():
        actual_rows = images[name]["medications"]
        counts["expected_medications"] += len(expected_rows)
        counts["output_medications"] += len(actual_rows)
        for index, (target, actual) in enumerate(zip_longest(expected_rows, actual_rows), 1):
            for offset, field in enumerate(FIELDS):
                truth = target[offset] if target else None
                outcome = actual[field] if actual else {}
                value = outcome.get("value")
                counts["emitted_values"] += value is not None
                if isinstance(truth, str):
                    counts["expected_values"] += 1
                    counts["exact_values"] += value == truth
                    matched = value is not None and normalize(value) == normalize(truth)
                    counts["normalized_values"] += matched
                    candidates = outcome.get("candidates", [])
                    counts["normalized_top_candidates"] += (
                        len(candidates) == 1 and normalize(candidates[0]["text"]) == normalize(truth)
                    )
                elif truth:
                    counts["expected_abstentions"] += 1
                    matched = value is None and outcome.get("status") == truth["status"]
                    counts["correct_abstentions"] += matched
                else:
                    matched = False
                if not matched:
                    discrepancies.append({"image": name, "row": index, "field": field,
                                          "expected": truth, "actual": outcome})
    return {**counts, "discrepancies": discrepancies}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("extracted_json", type=Path)
    parser.add_argument("expected_json", type=Path)
    args = parser.parse_args()
    result = evaluate(
        json.loads(args.extracted_json.read_text(encoding="utf-8")),
        json.loads(args.expected_json.read_text(encoding="utf-8")),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
