"""Compare local recognizers with reference crops and the existing draft pipeline."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
from statistics import median
from time import perf_counter
import unicodedata

import numpy as np
from PIL import Image
from paddleocr import PaddleOCR, TextRecognition

from ..common.document_draft import build_draft
from ..common.recognize import recognize_contrast_view
from ..medication_bag.evaluate_stage3 import match_lines, edit_distance

MODELS = {
    "original": ("PP-OCRv5_mobile_rec", "official_models/PP-OCRv5_mobile_rec"),
    "tuned": ("PP-OCRv5_mobile_rec", "stage3_run/inference"),
    "server": ("PP-OCRv5_server_rec", "sprint/PP-OCRv5_server_rec_infer"),
}
ROOT = Path(__file__).resolve().parents[1] / "common/artifacts/models"
RUNTIME = dict(device="cpu", enable_mkldnn=False, cpu_threads=2)
THRESHOLD = 0.90


def canonical(value):
    return "".join(unicodedata.normalize("NFKC", str(value)).casefold().split()) if value is not None else ""


def score_text(counts, role, expected, observed):
    for key in ("all", role):
        counts[f"{key}_lines"] += 1
        counts[f"{key}_exact"] += observed == expected
        counts[f"{key}_characters"] += len(expected)
        counts[f"{key}_edits"] += edit_distance(expected, observed)


def score_draft(counts, fields, item, draft):
    counts["images"] += 1
    counts["classified"] += item["kind"] == draft["document_type"]
    predicted = draft["medications"]
    counts["row_count_correct"] += len(predicted) == len(item["rows"])
    paired = len(predicted) == len(item["rows"])
    for index in range(max(len(predicted), len(item["rows"]))):
        wanted = item["rows"][index] if index < len(item["rows"]) else {}
        observed = predicted[index]["fields"] if index < len(predicted) else {}
        for key in item["rows"][0]:
            expected = canonical(wanted.get(key))
            got = canonical(observed.get(key, {}).get("candidate_value"))
            fields[key]["expected"] += bool(expected)
            fields[key]["filled_expected"] += bool(expected and got)
            fields[key]["filled"] += bool(got)
            fields[key]["correct"] += bool(expected and expected == got)
            fields[key]["wrong"] += bool(got and expected != got)
            paired &= expected == got
    counts["complete_pairing"] += paired


def quad(rect):
    x0, y0, x1, y1 = rect
    margin = max(2, round((y1 - y0) * 0.24))
    return [[x0-margin, y0-margin], [x1+margin, y0-margin],
            [x1+margin, y1+margin], [x0-margin, y1+margin]]


def run(arm, data):
    name, directory = MODELS[arm]
    directory = str(ROOT / directory)
    manifest = data / "manifest.json"
    items = json.loads(manifest.read_text())
    for item in items:
        path = data / item["file"]
        if sha256(path.read_bytes()).hexdigest() != item["sha256"]:
            raise ValueError(f"Fixture checksum mismatch: {path.name}")
    rec = TextRecognition(model_name=name, model_dir=directory, **RUNTIME)
    ocr = PaddleOCR(text_detection_model_name="PP-OCRv5_mobile_det",
                    text_detection_model_dir=str(ROOT / "official_models/PP-OCRv5_mobile_det"),
                    text_recognition_model_name=name, text_recognition_model_dir=directory,
                    use_doc_orientation_classify=False, use_doc_unwarping=False,
                    use_textline_orientation=False, text_rec_score_thresh=0.0, **RUNTIME)
    sections = defaultdict(lambda: defaultdict(Counter))
    latencies = []
    details = []
    for item in items:
        path = data / item["file"]
        regions = item["regions"]
        with Image.open(path) as image:
            crops = []
            for region in regions:
                x0, y0, x1, y1 = region["rect"]
                crop = image.crop((max(0, x0-3), max(0, y0-3), x1+3, y1+3))
                crops.append(np.asarray(crop.convert("RGB"))[:, :, ::-1].copy())
        start = perf_counter()
        crop_texts = [result["rec_text"] for result in rec.predict(crops, batch_size=6)]
        crop_time = perf_counter() - start
        if len(crop_texts) != len(regions):
            raise RuntimeError("Unexpected recognition result count")
        start = perf_counter()
        result, = ocr.predict(str(path))
        full_time = perf_counter() - start
        texts, polygons, scores = (result[key] for key in ("rec_texts", "rec_polys", "rec_scores"))
        if not len(texts) == len(polygons) == len(scores):
            raise RuntimeError("Unaligned OCR results")
        actual = [{"text": value, "polygon": poly.tolist(), "confidence": float(conf)}
                  for value, poly, conf in zip(texts, polygons, scores)]
        reference = [{"points": quad(region["rect"])} for region in regions]
        matches, used = match_lines(reference, actual)
        detected, detector_used = match_lines(reference, [{"polygon": p.tolist()} for p in result["dt_polys"]])
        start = perf_counter()
        second = recognize_contrast_view(ocr, path)
        draft = build_draft({"image": path.name, "lines": actual}, second_view=second, threshold=THRESHOLD)
        latencies.append({"crop_ms_per_line": crop_time * 1000 / len(regions),
                          "primary_ms": full_time * 1000,
                          "two_view_draft_ms": (full_time + perf_counter() - start) * 1000})
        for section in ("all", item["kind"], item["quality"], item["kind"] + "/" + item["quality"]):
            group = sections[section]
            score_draft(group["draft"], {key: group["field_" + key] for key in item["rows"][0]}, item, draft)
            geometry = group["geometry"]
            geometry["reference_regions"] += len(regions)
            geometry["detected_iou50"] += len(detected)
            geometry["recognized_iou50"] += len(matches)
            geometry["extra_detection_boxes"] += len(result["dt_polys"]) - len(detector_used)
            geometry["extra_recognition_boxes"] += len(actual) - len(used)
            for i, region in enumerate(regions):
                expected = canonical(region["text"])
                cropped = canonical(crop_texts[i])
                observed = canonical(actual[matches[i]]["text"]) if i in matches else ""
                score_text(group["crop"], region["role"], expected, cropped)
                score_text(group["full"], region["role"], expected, observed)
                if i in matches:
                    geometry["crop_exact_matched"] += cropped == expected
                    geometry["full_exact_matched"] += observed == expected
        details.append({"file": path.name, "classification": draft["document_type"],
                        "reason": draft["classification"]["reason"], "rows": len(draft["medications"]),
                        "line_errors": [{"role": region["role"], "expected": region["text"], "crop": crop_texts[i],
                                         "full": actual[matches[i]]["text"] if i in matches else None,
                                         "full_confidence": actual[matches[i]]["confidence"] if i in matches else None}
                                        for i, region in enumerate(regions)
                                        if i not in matches or canonical(region["text"]) != canonical(crop_texts[i])
                                        or canonical(region["text"]) != canonical(actual[matches[i]]["text"])]})
    return {"arm": arm, "manifest_sha256": sha256(manifest.read_bytes()).hexdigest(),
            "versions": {package: version(package) for package in ("paddleocr", "paddlex", "paddlepaddle", "Pillow", "numpy")},
            "sections": sections, "per_image_latency": latencies,
            "median_latency": {key: median(row[key] for row in latencies) for key in latencies[0]},
            "details": details}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=MODELS)
    parser.add_argument("data", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = run(args.arm, args.data)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
