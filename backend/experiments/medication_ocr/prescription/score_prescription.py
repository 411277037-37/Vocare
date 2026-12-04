"""Score prescription gating and review-only medication fields against manual truth."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from backend.experiments.medication_ocr.medication_bag.score_extraction import ratio
from backend.experiments.medication_ocr.medication_list.score_medication_list import key
from backend.experiments.medication_ocr.prescription.extract_prescription import FIELDS

PAIR_FIELDS = ("dosage", "frequency", "route", "duration", "quantity")


def score(expected, extracted):
    images = {image["image"]: image for image in extracted["images"]}
    if images.keys() != expected.keys() or len(images) != len(extracted["images"]):
        raise ValueError("Reference must match each evaluated image exactly once")
    counts, by_field, details = Counter(), {field: Counter() for field in FIELDS}, []
    for filename, truth in expected.items():
        image = images[filename]
        actual_type, expected_type = image["document_type"], truth["document_type"]
        actual_positive, expected_positive = actual_type == "prescription", expected_type == "prescription"
        counts["classification_correct"] += actual_positive == expected_positive
        counts["exact_type_correct"] += actual_type == expected_type
        counts["false_accepts"] += actual_positive and not expected_positive
        counts["false_rejects"] += not actual_positive and expected_positive
        targets = truth["medications"]
        actual_rows = image["medications"]
        counts["negative_documents_with_rows"] += not expected_positive and bool(actual_rows)
        expected_by_name, actual_by_name = defaultdict(list), defaultdict(list)
        for index, row in enumerate(targets):
            expected_by_name[key(row["name"])].append(index)
        for index, row in enumerate(actual_rows):
            actual_by_name[key(row["name"]["value"])].append(index)
        # Preserve the visual order of repeated names. If a duplicate is
        # missing or added, there is no reliable way to identify its peer.
        matched = {reference: actual for name, indices in expected_by_name.items()
                   if len(indices) == len(actual_by_name[name])
                   for reference, actual in zip(indices, actual_by_name[name])}
        used = set(matched.values())
        errors = []
        for index, target in enumerate(targets):
            row = actual_rows[matched[index]] if index in matched else {}
            if len(targets) > 1:
                counts["multi_rows"] += 1
                counts["correct_pairs"] += bool(row and all(
                    key(row[field]["value"]) == key(target[field]) for field in PAIR_FIELDS
                ))
            for field in FIELDS:
                item = row.get(field, {"value": None, "status": "unmatched_row"})
                value, goal = key(item["value"]), key(target[field])
                if goal is None:
                    by_field[field]["expected_blank"] += 1
                    if value is None:
                        continue
                    outcome = "unwanted"
                elif value is None:
                    outcome = "missing"
                else:
                    outcome = "correct" if value == goal else "wrong"
                by_field[field][outcome] += 1
                if outcome != "correct":
                    errors.append({"medication": target["name"], "field": field,
                                   "expected": target[field], "outcome": outcome, "output": item})
        for index, row in enumerate(actual_rows):
            if index in used:
                continue
            for field in FIELDS:
                if row[field]["value"] is not None:
                    by_field[field]["extra"] += 1
                    errors.append({"medication": row["name"]["value"], "field": field,
                                   "outcome": "extra", "output": row[field]})
        details.append({"image": filename, "expected_document_type": expected_type,
                        "document_type": actual_type, "warnings": image["warnings"], "errors": errors})
    for category_counts in by_field.values():
        counts.update(category_counts)
    expected_fields = counts["correct"] + counts["missing"] + counts["wrong"]
    emitted_fields = counts["correct"] + counts["wrong"] + counts["unwanted"] + counts["extra"]
    return {
        "documents": len(images), "confidence_threshold": extracted["confidence_threshold"],
        "document_classification_accuracy": ratio(counts["classification_correct"], len(images)),
        "exact_document_type_accuracy": ratio(counts["exact_type_correct"], len(images)),
        "field_accuracy": ratio(counts["correct"], expected_fields),
        "coverage": ratio(counts["correct"] + counts["wrong"], expected_fields),
        "wrong_fill_rate": ratio(emitted_fields - counts["correct"], emitted_fields),
        "multi_medication_pairing_accuracy": ratio(counts["correct_pairs"], counts["multi_rows"]),
        "counts": dict(counts), "by_field": {field: dict(values) for field, values in by_field.items()},
        "images": details,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("expected", type=Path)
    parser.add_argument("extracted", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    expected = json.loads(args.expected.read_text(encoding="utf-8"))
    extracted = json.loads(args.extracted.read_text(encoding="utf-8"))
    args.output.write_text(json.dumps(score(expected, extracted), ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
