"""Local OCR caching, restricted to the assigned new-image list."""
from argparse import ArgumentParser
from pathlib import Path
import json

from backend.experiments.medication_ocr.common.recognize import make_ocr, recognize, recognize_contrast_view

MODELS=Path(__file__).resolve().parents[2]/"common/artifacts/models"


def main():
    p=ArgumentParser()
    p.add_argument("listing",type=Path)
    p.add_argument("output",type=Path)
    a=p.parse_args()
    model=make_ocr(MODELS/"official_models/PP-OCRv5_mobile_det",MODELS/"stage3_run/inference")
    a.output.mkdir(parents=True,exist_ok=True)
    for item in a.listing.read_text().splitlines():
        image=Path(item)
        out=a.output/(image.stem+".json")
        if not out.exists():
            data=[recognize(model,image),recognize_contrast_view(model,image)]
            with out.open("x") as stream:
                json.dump(data,stream,ensure_ascii=False)


if __name__=="__main__":
    main()
