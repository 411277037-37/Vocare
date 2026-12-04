"""Run PP-OCRv5 on local synthetic or otherwise authorized images."""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

DETECTION_MODEL = "PP-OCRv5_mobile_det"
RECOGNITION_MODEL = "PP-OCRv5_mobile_rec"


def make_ocr(det_model_dir: Path | None, rec_model_dir: Path | None):
    from paddleocr import PaddleOCR

    return PaddleOCR(
        text_detection_model_name=DETECTION_MODEL,
        text_recognition_model_name=RECOGNITION_MODEL,
        text_detection_model_dir=str(det_model_dir) if det_model_dir else None,
        text_recognition_model_dir=str(rec_model_dir) if rec_model_dir else None,
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
        text_rec_score_thresh=0.0,
        device="cpu",
        enable_mkldnn=False,
    )


def recognize(ocr, image: Path) -> dict:
    start = perf_counter()
    results = ocr.predict(str(image))
    if len(results) != 1:
        raise RuntimeError("Expected one OCR result for a single image")
    result = results[0]
    texts, polygons, scores = (result[key] for key in ("rec_texts", "rec_polys", "rec_scores"))
    if not len(texts) == len(polygons) == len(scores):
        raise RuntimeError("OCR lines, polygons and scores are not aligned")
    lines = [
        {
            "text": text,
            "polygon": [[int(x), int(y)] for x, y in polygon],
            "confidence": float(score),
        }
        for text, polygon, score in zip(texts, polygons, scores)
    ]
    return {
        "image": image.name,
        "inference_seconds": round(perf_counter() - start, 3),
        "lines": lines,
    }


def recognize_contrast_view(ocr, image: Path) -> dict:
    from PIL import Image, ImageFilter

    with Image.open(image) as source:
        contrast = source.convert("RGB").filter(ImageFilter.UnsharpMask(radius=1.3, percent=85, threshold=3))
        scale = min(1.5, max(1.0, 1200 / max(source.size)))
        width, height = source.size
        view = contrast.resize((round(width * scale), round(height * scale)), Image.Resampling.BICUBIC)
    with TemporaryDirectory() as directory:
        transformed = Path(directory) / "contrast.png"
        view.save(transformed)
        result = recognize(ocr, transformed)
    result["image"] = image.name
    for line in result["lines"]:
        line["polygon"] = [[x * width / view.width, y * height / view.height] for x, y in line["polygon"]]
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", type=Path, nargs="+")
    parser.add_argument("--det-model-dir", type=Path)
    parser.add_argument("--rec-model-dir", type=Path)
    parser.add_argument("--output", type=Path, help="Write JSON to this file instead of stdout")
    parser.add_argument("--contrast-view", action="store_true",
                        help="Run the same OCR models on a sharpened secondary view")
    args = parser.parse_args()
    for path in (args.det_model_dir, args.rec_model_dir):
        if path is not None and not path.is_dir():
            parser.error(f"Model directory does not exist: {path}")
    for image in args.images:
        if not image.is_file() or image.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            parser.error(f"Expected a local PNG, JPEG or WebP image: {image}")
    with redirect_stdout(sys.stderr):
        ocr = make_ocr(args.det_model_dir, args.rec_model_dir)
        infer = recognize_contrast_view if args.contrast_view else recognize
        images = [infer(ocr, image) for image in args.images]
    output = {
        "detection_model": DETECTION_MODEL,
        "recognition_model": RECOGNITION_MODEL,
        "device": "cpu",
        "view": "contrast" if args.contrast_view else "original",
        "images": images,
    }
    encoded = json.dumps(output, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(encoded, encoding="utf-8")
    else:
        print(encoded, end="")


if __name__ == "__main__":
    main()
