"""Score held-out medication OCR using geometric line matching and frozen extraction."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path

import cv2
import numpy as np

from backend.experiments.medication_ocr.medication_bag.evaluate_fields import evaluate as evaluate_fields
from backend.experiments.medication_ocr.medication_bag.evaluate_fields import normalize
from backend.experiments.medication_ocr.medication_bag.evaluate_samples import edit_distance
from backend.experiments.medication_ocr.medication_bag.extract_fields import FIELDS, extract_image
from backend.experiments.medication_ocr.medication_bag.make_stage3_dataset import write_json


def match_lines(expected, actual):
    """Match independently of text and reading order, highest overlap first."""
    references = [cv2.convexHull(np.array(line["points"], dtype=np.float32)) for line in expected]
    predictions = [cv2.convexHull(np.array(line["polygon"], dtype=np.float32)) for line in actual]
    candidates = []
    for i, reference in enumerate(references):
        for j, prediction in enumerate(predictions):
            overlap, _ = cv2.intersectConvexConvex(reference, prediction)
            union = cv2.contourArea(reference) + cv2.contourArea(prediction) - overlap
            if union > 0 and overlap / union >= 0.5:
                candidates.append((overlap / union, i, j))
    matches, used = {}, set()
    for _, i, j in sorted(candidates, key=lambda pair: (-pair[0], pair[1], pair[2])):
        if i not in matches and j not in used:
            matches[i] = j
            used.add(j)
    return matches, used


def score_document(expected, actual, angle):
    # Compare text in de-skewed reading order independently of line splits.
    # Assign boxes to the closest annotated row before sorting left to right.
    radians = math.radians(angle)
    sine, cosine = math.sin(radians), math.cos(radians)

    def center(points):
        x, y = np.mean(points, axis=0)
        return x * cosine - y * sine, x * sine + y * cosine

    reference = [(center(line["points"]), line["transcription"]) for line in expected]
    prediction = [(center(line["polygon"]), line["text"]) for line in actual]
    rows = []
    for (_, y), _ in sorted(reference, key=lambda line: line[0][1]):
        if not rows or y - rows[-1] > 16:
            rows.append(y)

    def reading_order(lines):
        def position(line):
            (x, y), _ = line
            row = min(range(len(rows)), key=lambda index: abs(rows[index] - y))
            return row, x
        return normalize("".join(text for _, text in sorted(lines, key=position)))

    truth = reading_order(reference)
    return len(truth), edit_distance(truth, reading_order(prediction))


def score_text(expected, actual):
    matches, used = match_lines(expected, actual)
    counts = Counter(reference_lines=len(expected), matched_lines=len(matches),
                     extra_lines=len(actual) - len(used))
    errors = []
    for i, reference in enumerate(expected):
        target = reference["transcription"]
        counts["characters"] += len(target)
        if i in matches:
            guess = actual[matches[i]]["text"]
            edits = edit_distance(target, guess)
            counts["matched_characters"] += len(target)
            counts["matched_edits"] += edits
            category = "recognition"
        else:
            guess = ""
            edits = len(target)
            category = "unmatched_reference"
        counts["edits"] += edits
        if edits:
            errors.append({"category": category, "reference": target, "prediction": guess})
    for j, candidate in enumerate(actual):
        if j not in used:
            guess = candidate["text"]
            counts["edits"] += len(guess)
            errors.append({"category": "unmatched_prediction", "prediction": guess})
    return counts, errors


def score_fields(image, expected, threshold):
    extracted = extract_image(image, threshold)
    result = evaluate_fields({"images": [extracted]}, {image["image"]: expected})
    discrepancies = result.pop("discrepancies")
    counts = Counter(result)
    counts["expected_positions_emitted"] = sum(
        isinstance(truth, str) and row[field]["value"] is not None
        for truth_row, row in zip(expected, extracted["medications"])
        for field, truth in zip(FIELDS, truth_row)
    )
    statuses = Counter(item["actual"].get("status", "missing_row") for item in discrepancies)
    return counts, statuses, discrepancies


def ratio(numerator, denominator):
    return round(numerator / denominator, 6) if denominator else None


def summarize(text, fields, oracle, statuses):
    return {
        "ocr": {
            **text,
            "document_cer": ratio(text["document_edits"], text["document_characters"]),
            "geometric_cer": ratio(text["edits"], text["characters"]),
            "matched_line_cer": ratio(text["matched_edits"], text["matched_characters"]),
        },
        "fields": {
            **fields,
            "accuracy": ratio(fields["normalized_values"], fields["expected_values"]),
            "coverage": ratio(fields["expected_positions_emitted"], fields["expected_values"]),
            "emitted_precision": ratio(fields["normalized_values"], fields["emitted_values"]),
            "discrepancy_statuses": dict(statuses),
        },
        "oracle_fields": {
            "accuracy": ratio(oracle["normalized_values"], oracle["expected_values"]),
            "expected_values": oracle["expected_values"],
        },
    }


def evaluate(dataset, split, results, threshold=0.90):
    manifest_path = dataset / "manifest.json"
    manifest_bytes = manifest_path.read_bytes()
    split_manifest = json.loads(manifest_bytes)["splits"][split]
    entries = split_manifest["images"]
    directory = dataset / split
    for name, digest in split_manifest["annotation_sha256"].items():
        if sha256((directory / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"Annotation has changed: {split}/{name}")
    expected_fields = json.loads((directory / "expected_fields.json").read_text(encoding="utf-8"))
    labels = {}
    for line in (directory / "det_labels.txt").read_text(encoding="utf-8").splitlines():
        path, annotation = line.split("\t", 1)
        labels[Path(path).name] = json.loads(annotation)
    images = {image["image"]: image for image in results["images"]}
    if len(images) != len(results["images"]) or not (
        images.keys() == labels.keys() == expected_fields.keys() == {item["image"] for item in entries}
    ):
        raise ValueError("OCR results and annotations must match the split exactly")

    groups, examples = {}, []
    for entry in entries:
        name = entry["image"]
        if sha256((directory / "images" / name).read_bytes()).hexdigest() != entry["sha256"]:
            raise ValueError(f"Image has changed: {name}")
        image = images[name]
        text, text_errors = score_text(labels[name], image["lines"])
        text["document_characters"], text["document_edits"] = score_document(
            labels[name], image["lines"], entry["angle"])
        fields, statuses, field_errors = score_fields(image, expected_fields[name], threshold)
        oracle_image = {"image": name, "lines": [
            {"text": box["transcription"], "polygon": box["points"], "confidence": 1.0}
            for box in labels[name]
        ]}
        oracle, _, _ = score_fields(oracle_image, expected_fields[name], threshold)
        for group in ("all", f"effect:{entry['effect']}", f"template:{entry['template']}"):
            totals = groups.setdefault(group, (Counter(), Counter(), Counter(), Counter()))
            for total, measured in zip(totals, (text, fields, oracle, statuses)):
                total.update(measured)
        if text_errors or field_errors:
            examples.append({"image": name, "ocr_errors": text_errors, "field_errors": field_errors})
    return {
        "split": split,
        "manifest_sha256": sha256(manifest_bytes).hexdigest(),
        "confidence_threshold": threshold,
        "images": len(images),
        "groups": {group: summarize(*totals) for group, totals in groups.items()},
        "examples": examples,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("ocr_json", type=Path)
    parser.add_argument("--split", choices=("validation", "test"), default="test")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    write_json(args.output, evaluate(
        args.dataset, args.split, json.loads(args.ocr_json.read_text(encoding="utf-8"))))
