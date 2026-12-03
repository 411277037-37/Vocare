"""Score routing and extraction by document type against manual annotations."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

from backend.experiments.medication_ocr.common.recognize_medication_document import EXTRACTORS
from backend.experiments.medication_ocr.prescription.extract_prescription import FIELDS
from backend.experiments.medication_ocr.prescription.score_prescription import score


def evaluate(expected, extracted):
    images = {item["image"]: item for item in extracted["images"]}
    if images.keys() != expected.keys() or len(images) != len(extracted["images"]):
        raise ValueError("Expected one result per reference image")
    empty = {"value": None, "status": "missing", "candidates": []}
    confusion = {}
    for name, item in expected.items():
        counts = confusion.setdefault(item["document_type"], Counter())
        counts[images[name]["document_type"]] += 1
    per_type = {}
    for kind in EXTRACTORS:
        # Only the entries emitted by this extractor count toward its precision.
        # Any routed record for the wrong reference type becomes an extra fill.
        reference = {name: {
            "document_type": "prescription" if item["document_type"] == kind else "unknown",
            "medications": item["medications"] if item["document_type"] == kind else [],
        } for name, item in expected.items()}
        entries = []
        for item in images.values():
            routed = item["document_type"] == kind
            normalized = [{f: row.get(f, empty) for f in FIELDS} for row in item["medications"]] if routed else []
            entries.append({**item, "document_type": "prescription" if routed else "unknown",
                            "warnings": item.get("warnings", []), "medications": normalized})
        result = score(reference, {**extracted, "images": entries})
        result.pop("exact_document_type_accuracy")
        for detail in result["images"]:
            detail["expected_document_type"] = expected[detail["image"]]["document_type"]
            detail["document_type"] = images[detail["image"]]["document_type"]
        group = confusion.get(kind, {})
        result["correctly_classified"] = group.get(kind, 0)
        result["reference_documents"] = sum(group.values())
        per_type[kind] = result
    total_correct = sum(counts.get(kind, 0) for kind, counts in confusion.items())
    negative_records = sum(
        item["document_type"] not in EXTRACTORS and bool(images[name]["medications"])
        for name, item in expected.items()
    )
    return {"documents": len(images), "classification_correct": total_correct,
            "negative_documents_with_records": negative_records,
            "classification_accuracy": total_correct / len(images) if images else None,
            "confusion": confusion, "by_type": per_type}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("expected", type=Path)
    parser.add_argument("extracted", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    expected = json.loads(args.expected.read_text(encoding="utf-8"))
    extracted = json.loads(args.extracted.read_text(encoding="utf-8"))
    args.output.write_text(json.dumps(evaluate(expected, extracted), ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
