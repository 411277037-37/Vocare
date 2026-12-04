"""Run the unmodified PaddleOCR and unified draft modules in an isolated process."""
import json
import os
from pathlib import Path
import sys

from backend.experiments.medication_ocr.common.document_draft import build_draft
from backend.experiments.medication_ocr.common.recognize import make_ocr, recognize, recognize_contrast_view


def main():
    image, output, detection, recognition = map(Path, sys.argv[1:])
    os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"
    model = make_ocr(detection, recognition)
    draft = build_draft(recognize(model, image), second_view=recognize_contrast_view(model, image))
    output.write_text(json.dumps(draft, ensure_ascii=False, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    main()
