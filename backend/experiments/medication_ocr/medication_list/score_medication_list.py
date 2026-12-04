"""Score named medication rows and count unwanted or cross-row field values."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

from backend.experiments.medication_ocr.medication_bag.evaluate_fields import normalize
from backend.experiments.medication_ocr.medication_list.extract_medication_list import FIELDS
from backend.experiments.medication_ocr.medication_bag.score_extraction import ratio


def key(text):
    return normalize(text).casefold() if text is not None else None


def score(expected, extracted):
    images = {image["image"]: image for image in extracted["images"]}
    if images.keys() != expected.keys() or len(images) != len(extracted["images"]):
        raise ValueError("OCR and manual reference must contain the same unique documents")
    totals, by_field, errors = Counter(), {field: Counter() for field in FIELDS}, []
    for filename, truth in expected.items():
        image = images[filename]
        rows = image["medications"]
        targets = {key(row["name"]): row for row in truth}
        if len(targets) != len(truth):
            raise ValueError(f"Repeated reference name in {filename}; use explicit row identities")
        emissions = Counter(key(row["name"]["value"]) for row in rows)
        matched = {key(row["name"]["value"]): row for row in rows
                   if key(row["name"]["value"]) in targets and emissions[key(row["name"]["value"])] == 1}
        totals["blank_documents"] += not truth
        totals["blank_documents_with_records"] += not truth and bool(rows)
        totals["expected_medications"] += len(truth)
        details = []
        for identity, target in targets.items():
            row = matched.get(identity, {})
            if len(truth) > 1:
                totals["multi_medication_rows"] += 1
                totals["correct_multi_medication_pairings"] += bool(
                    row and all(key(row[field]["value"]) == key(target[field])
                                for field in ("dosage", "frequency"))
                )
            for field in FIELDS:
                item = row.get(field, {"value": None, "status": "unmatched_row"})
                result = key(item["value"])
                goal = key(target[field])
                if goal is None:
                    by_field[field]["expected_blank"] += 1
                    if result is None:
                        continue
                    outcome = "unwanted"
                elif result is None:
                    outcome = "missing"
                else:
                    outcome = "correct" if result == goal else "wrong"
                by_field[field][outcome] += 1
                if outcome != "correct":
                    details.append({"drug": target["name"], "field": field, "outcome": outcome,
                                    "expected": target[field], "output": item})
        for row in rows:
            identity = key(row["name"]["value"])
            if identity in matched:
                continue
            for field in FIELDS:
                if row[field]["value"] is not None:
                    by_field[field]["extra"] += 1
                    details.append({"drug": row["name"]["value"], "field": field,
                                    "outcome": "extra", "output": row[field]})
        errors.append({"image": filename, "warnings": image["warnings"], "errors": details})
    for counts in by_field.values():
        totals.update(counts)
    expected_values = totals["correct"] + totals["wrong"] + totals["missing"]
    emitted = totals["correct"] + totals["wrong"] + totals["unwanted"] + totals["extra"]
    return {
        "documents": len(images), "confidence_threshold": extracted["confidence_threshold"],
        "accuracy": ratio(totals["correct"], expected_values),
        "coverage": ratio(totals["correct"] + totals["wrong"], expected_values),
        "wrong_fill_rate": ratio(emitted - totals["correct"], emitted),
        "multi_medication_pairing_accuracy": ratio(totals["correct_multi_medication_pairings"],
                                                   totals["multi_medication_rows"]),
        "counts": dict(totals), "by_field": {field: dict(value) for field, value in by_field.items()},
        "images": errors,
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
