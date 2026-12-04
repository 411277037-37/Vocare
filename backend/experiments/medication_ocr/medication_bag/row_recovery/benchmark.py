"""Compare parser and gated results on fresh synthetic originals."""
from argparse import ArgumentParser
from collections import Counter,defaultdict
from hashlib import sha256
import json
from pathlib import Path
from PIL import Image

from backend.experiments.medication_ocr.medication_bag.capture_quality.quality import Limits, canonical, inspect, judge
from backend.experiments.medication_ocr.medication_bag.capture_quality.benchmark import safe_for_review
from backend.experiments.medication_ocr.medication_bag.robustness.assess import intersects, bounds
from backend.experiments.medication_ocr.medication_bag.row_recovery.gate import judge_recovered
from backend.experiments.medication_ocr.medication_bag.row_recovery.recover import parts, recover


def audit(item, raw, old, new):
    """Count structural symptoms on the original OCR view, before accepting fields."""
    hits=Counter()
    row_has_text=defaultdict(bool)
    row_has_name=defaultdict(bool)
    for r in item["regions"]:
        raw_lines=[line for line in raw["lines"] if line["text"].strip() and intersects(r["box"],bounds(line["polygon"]))]
        row_has_text[r["row"]]|=bool(raw_lines)
        if "name" in r["keys"]:
            name=item["fields"][r["row"]]["name"]
            row_has_name[r["row"]]|=any(canonical(name) in canonical(line["text"]) for line in raw_lines)
        if not raw_lines:
            hits["uncovered_regions"]+=1
    visible={r["row"] for r in item["regions"]}
    if len(old)!=len(item["fields"]):
        hits["old_count_mismatch"]+=1
    if len(new)!=len(item["fields"]):
        hits["new_count_mismatch"]+=1
    hits["visible_rows_without_ocr_box"]+=sum(not row_has_text[i] for i in visible)
    hits["visible_rows_with_box_but_name_unread"]+=sum(row_has_text[i] and not row_has_name[i] for i in visible)
    for line in raw["lines"]:
        if line["confidence"]<.90:continue
        split=parts(line["text"])
        if len(split)>1:
            hits["explicit_multi_field_boxes"]+=1
        overlapping=[r for r in item["regions"] if intersects(r["box"],bounds(line["polygon"]))]
        if len({r["row"] for r in overlapping})>1:
            hits["box_spans_multiple_rows"]+=1
    for arm,rows in (("old",old),("new",new)):
        for i,row in enumerate(rows):
            if i>=len(item["fields"]):continue
            for key,value in row.items():
                if canonical(value)!=canonical(item["fields"][i][key]) and any(
                     j!=i and canonical(value)==canonical(other[key]) for j,other in enumerate(item["fields"])):
                    hits[arm+"_possible_cross_row"]+=1
    return hits


def tally(c,truth,raw_kind,raw_rows,out,reviewable):
    c["documents"]+=1
    c["classified"]+=raw_kind=="medication_bag"
    c["row_count_correct"]+=len(raw_rows)==len(truth)
    c["complete_multi"]+=len(raw_rows)==len(truth) and all(
        all(canonical(r.get(k))==canonical(v) for k,v in t.items()) for r,t in zip(raw_rows,truth))
    c["slots"]+=sum(len(r) for r in truth)
    for key,rows in (("parser",raw_rows),("gated",out["rows"])):
        for i,row in enumerate(rows):
            c[key+"_filled"]+=len(row)
            if i<len(truth):
                c[key+"_covered"]+=len(row)
                c[key+"_wrong"]+=sum(canonical(v)!=canonical(truth[i][k]) for k,v in row.items())
            else:
                c[key+"_wrong"]+=len(row)
    c["reviewable"]+=reviewable
    c[out["decision"]]+=1
    c["false_accept"]+=out["decision"]=="review" and not safe_for_review(out["rows"],truth)
    c["false_reject"]+=out["decision"]!="review" and reviewable
    c["clean_parser_fail_as_retake"]+=out["decision"]=="retake" and not any(
        reason in {"low_resolution","blur","crop_suspected"} for reason in out["reason_codes"])


def rates(c):
    def r(n,d):
        return round(c[n]/c[d],6) if c[d] else None
    return {**dict(c),"classification_rate":r("classified","documents"),
            "row_count_accuracy":r("row_count_correct","documents"),"complete_pairing_rate":r("complete_multi","documents"),
            "parser_coverage":r("parser_covered","slots"),"parser_wrong_fill":r("parser_wrong","parser_filled"),
            "gated_coverage":r("gated_covered","slots"),"gated_wrong_fill":r("gated_wrong","gated_filled"),
            "false_accept_per_review":r("false_accept","review"),"false_accept_per_photo":r("false_accept","documents"),
            "false_reject_rate":r("false_reject","reviewable")}


def main():
    p=ArgumentParser()
    p.add_argument("split",choices=("development","validation"))
    for name in ("data","cache","limits","output"):
        p.add_argument(name,type=Path)
    args=p.parse_args()
    limits=Limits(**json.loads(args.limits.read_text())["limits"])
    data=json.loads((args.data/"manifest.json").read_text())
    bins=defaultdict(Counter)
    diagnosis=Counter()
    details=[]
    for item in data:
        if item["split"]!=args.split:continue
        path=args.data/(item["id"]+".jpg")
        if sha256(path.read_bytes()).hexdigest()!=item["sha256"]:raise ValueError("Fixture hash changed")
        a,b=json.loads((args.cache/(item["id"]+".json")).read_text())
        with Image.open(path) as im:
            o=inspect(im,a,b)
        old=judge(o,limits)
        out,(k1,rows),issues=judge_recovered(o,a,b,limits)
        good=safe_for_review(o.rows,item["fields"]) or safe_for_review(rows,item["fields"])
        found=audit(item,a,o.rows,rows)
        diagnosis.update(found)
        details.append({"id":item["id"],"effect":item["effect"],"layout":item["layout"],"old":old,"new":out,
                        "parser_issues":issues,"geometry_diagnosis":dict(found),
                        "old_rows":o.rows,"new_rows":rows})
        for label in ("overall",item["layout"],item["effect"]):
            tally(bins["old",label],item["fields"],o.primary_kind,o.rows,old,good)
            tally(bins["new",label],item["fields"],k1,rows,out,good)
    result={"split":args.split,"scores":{"/".join(key):rates(c) for key,c in bins.items()},
            "geometry_diagnosis":dict(diagnosis),"details":details}
    with args.output.open("x") as out:json.dump(result,out,ensure_ascii=False,indent=2)


if __name__=="__main__":
    main()
