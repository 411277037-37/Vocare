import argparse
import json
from pathlib import Path
import resource
from tempfile import TemporaryDirectory
from time import perf_counter

from PIL import Image
from backend.experiments.medication_ocr.common.recognize import make_ocr, recognize, recognize_contrast_view
from backend.experiments.medication_ocr.medication_bag.robustness.preprocess import variants

MODELS = Path(__file__).resolve().parents[2]/"common/artifacts/models"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("list", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--primary", action="store_true")
    p.add_argument("--skip-preprocessing", action="store_true")
    args = p.parse_args()
    model = make_ocr(MODELS/"official_models/PP-OCRv5_mobile_det", MODELS/"stage3_run/inference")
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as scratch:
        for name in args.list.read_text().splitlines():
            path = Path(name).resolve()
            target = args.output/(path.stem+".json")
            if target.exists():
                continue
            with Image.open(path) as im:
                t = perf_counter()
                images = {} if args.skip_preprocessing else variants(im)
                prep = perf_counter()-t
                width,height = im.size
            results = {"seconds":{"prepare":prep}}
            if args.primary:
                t = perf_counter()
                results["primary"] = recognize(model,path)
                results["seconds"]["primary"] = perf_counter()-t
                results["legacy_contrast"] = recognize_contrast_view(model,path)
            for mode, im in images.items():
                temp = Path(scratch)/"processed.png"
                im.save(temp)
                t = perf_counter()
                record = recognize(model,temp)
                for line in record["lines"]:
                    line["polygon"] = [[x*width/im.width,y*height/im.height] for x,y in line["polygon"]]
                results[mode] = record
                results["seconds"][mode] = perf_counter()-t
            results["maxrss"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            temp = target.with_suffix(".tmp")
            temp.write_text(json.dumps(results,ensure_ascii=False))
            temp.replace(target)


if __name__ == "__main__":
    main()
