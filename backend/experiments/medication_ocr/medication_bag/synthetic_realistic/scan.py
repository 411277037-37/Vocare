"""Cache both views for only the requested synthetic split."""
import argparse
import json
from pathlib import Path

from backend.experiments.medication_ocr.common.recognize import make_ocr, recognize, recognize_contrast_view

ROOT = Path(__file__).resolve().parent
MODELS = ROOT.parents[1] / "common/artifacts/models"


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("split", choices=("train", "val", "test"))
    cli.add_argument("output", type=Path)
    cli.add_argument("--start", type=int, default=0)
    cli.add_argument("--stop", type=int)
    args = cli.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    model = make_ocr(MODELS / "official_models/PP-OCRv5_mobile_det", MODELS / "stage3_run/inference")
    for name in (ROOT / f"splits/{args.split}.txt").read_text().splitlines()[args.start:args.stop]:
        image = ROOT / name
        out = args.output / f"{image.stem}.json"
        if not out.exists():
            result = [recognize(model, image), recognize_contrast_view(model, image)]
            if not out.exists():
                with out.open("x") as file:
                    json.dump(result, file, ensure_ascii=False)


if __name__ == "__main__":
    main()
