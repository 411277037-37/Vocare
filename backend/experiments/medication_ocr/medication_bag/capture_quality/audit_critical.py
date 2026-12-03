"""Use synthetic ground-truth regions to audit raw OCR independently of the gate."""
from argparse import ArgumentParser
from collections import Counter
from pathlib import Path
from random import Random
import json

from backend.experiments.medication_ocr.medication_bag.capture_quality.quality import canonical
from backend.experiments.medication_ocr.medication_bag.robustness.assess import bounds, intersects
from backend.experiments.medication_ocr.medication_bag.synthetic_realistic.generate import LAYOUTS, render, WIDTH, HEIGHT


def main():
    p=ArgumentParser(description=__doc__)
    for name in ("source","cache","reports","output"):
        p.add_argument(name,type=Path)
    args=p.parse_args()
    fonts=((Path("/System/Library/Fonts/STHeiti Medium.ttc"),0),
           (Path("/System/Library/Fonts/Supplemental/Songti.ttc"),2))
    items=json.loads((args.source/"manifest.json").read_text())
    result={}
    for split,offset in (("development",50),("validation",90)):
        accepted={r["id"] for r in json.loads((args.reports/f"{split}.json").read_text())["details"]
                  if r["outcome"]["decision"]=="review"}
        counts=Counter()
        examples=[]
        for i,(layout,*_) in enumerate(LAYOUTS):
            doc=f"quality-{split}-{layout}"
            _,labels,_=render(i,offset+i,fonts,Random(doc))
            for item in items:
                if item["document"]!=doc:
                    continue
                ident=item["id"]
                a,_=json.loads((args.cache/(ident+".json")).read_text())
                from PIL import Image
                with Image.open(args.source/(ident+".jpg")) as image:
                    width,height=image.size
                targets=[]
                for label in labels:
                    if label["component"] not in {"value","label"}:
                        continue
                    x1,y1,x2,y2=label["bounds"]
                    if item["effect"]=="cropped":
                        x1,x2,y1,y2=x1-146,x2-146,y1-88,y2-88
                    elif item["effect"]=="low_resolution":
                        x1,x2,y1,y2=x1*width/WIDTH,x2*width/WIDTH,y1*height/HEIGHT,y2*height/HEIGHT
                    if 0<=x1<x2<=width and 0<=y1<y2<=height:
                        targets.append((label,(x1,y1,x2,y2)))
                for idx,line in enumerate(a["lines"]):
                    if not line["text"].strip():
                        continue
                    region=bounds(line["polygon"])
                    matched=[label for label,box in targets if intersects(box,region)]
                    if len(matched)>1:
                        counts["merged_boxes"]+=1
                        if len({label["row_id"] for label in matched if label["row_id"]})>1:
                            counts["boxes_covering_multiple_rows"]+=1
                        continue
                    if not matched or line["confidence"]<.90:
                        continue
                    label=matched[0]
                    if label["component"]!="value" or label["field"] not in {"name","dosage"}:
                        continue
                    key=label["field"]
                    counts[f"compared_{key}"]+=1
                    if canonical(label["transcription"])!=canonical(line["text"]):
                        counts[f"wrong_{key}"]+=1
                        counts[f"wrong_in_review_image_{key}"]+=ident in accepted
                        examples.append({"id":ident,"line":idx,"field":key,"row":label["row_id"],"expected":label["transcription"],
                                         "observed":line["text"],"confidence":line["confidence"]})
        result[split]={"counts":dict(counts),"examples":examples}
    with args.output.open("x") as out:
        json.dump(result,out,ensure_ascii=False,indent=2)
        out.write("\n")


if __name__=="__main__":
    main()
