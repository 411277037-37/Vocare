"""Compare review-only fields with fixed, manually annotated medication bags."""
from __future__ import annotations

import argparse
from collections import Counter
from itertools import zip_longest
import json
from pathlib import Path

from backend.experiments.medication_ocr.medication_bag.evaluate_fields import normalize
from backend.experiments.medication_ocr.medication_bag.extract_fields import FIELDS


def ratio(numerator: int, denominator: int):
    return numerator / denominator if denominator else None


def score(expected: dict, extracted: dict) -> dict:
    images = {image["image"]: image for image in extracted["images"]}
    if images.keys() != expected.keys() or len(images) != len(extracted["images"]):
        raise ValueError("Expected one result for every annotated bag")
    counts = Counter()
    field_counts = {field: Counter() for field in FIELDS}
    details = []
    for name, targets in expected.items():
        image = images[name]
        rows = image["medications"]
        checks = []
        counts["negative_bags"] += not targets
        counts["negative_bags_with_records"] += not targets and bool(rows)
        false_values = 0
        for index, (target, row) in enumerate(zip_longest(targets, rows)):
            for field, truth in zip(FIELDS, target or [None] * len(FIELDS)):
                output = row[field] if row else {"value": None, "status": "missing_row"}
                value = output["value"]
                if truth is None:
                    if target is not None:
                        counts["explicit_blank_slots"] += 1
                    if value is None:
                        continue
                    result = "unwanted_fill" if target is not None else "extra_row_value"
                    false_values += 1
                elif value is None:
                    result = "missing"
                else:
                    allowed = [truth] if isinstance(truth, str) else truth
                    result = ("correct" if normalize(value).casefold()
                              in {normalize(item).casefold() for item in allowed} else "wrong")
                field_counts[field][result] += 1
                checks.append({"row": index + 1, "field": field, "expected": truth,
                               "outcome": result, "output": output})
        counts["negative_bags_with_fills"] += not targets and bool(false_values)
        counts["expected_rows"] += len(targets)
        counts["output_rows"] += len(rows)
        details.append({"image": name, "expected_rows": len(targets), "output_rows": len(rows),
                        "warnings": image["warnings"], "checks": checks})
    for fields in field_counts.values():
        counts.update(fields)
    positive = counts["correct"] + counts["wrong"] + counts["missing"]
    output = counts["correct"] + counts["wrong"] + counts["unwanted_fill"] + counts["extra_row_value"]
    return {
        "confidence_threshold": extracted["confidence_threshold"],
        "counts": dict(counts), "by_field": {key: dict(value) for key, value in field_counts.items()},
        "accuracy": ratio(counts["correct"], positive),
        "coverage": ratio(counts["correct"] + counts["wrong"], positive),
        "wrong_fill_rate": ratio(output - counts["correct"], output),
        "negative_bag_fill_rate": ratio(counts["negative_bags_with_fills"], counts["negative_bags"]),
        "explicit_blank_fill_rate": ratio(counts["unwanted_fill"], counts["explicit_blank_slots"]),
        "images": details,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("expected", type=Path)
    parser.add_argument("extracted", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = score(json.loads(args.expected.read_text(encoding="utf-8")),
                   json.loads(args.extracted.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
