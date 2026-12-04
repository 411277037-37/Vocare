"""Calibrate on development and evaluate validation once with locked limits."""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
from itertools import product
import json
from pathlib import Path

from PIL import Image

from backend.experiments.medication_ocr.medication_bag.capture_quality.quality import (
    ESSENTIAL, Limits, canonical, inspect, judge,
)
from backend.experiments.medication_ocr.medication_bag.robustness.candidate import KEYS


def safe_for_review(rows,gold):
    return len(rows)==len(gold) and all(
        all(canonical(row.get(k))==canonical(expected[k]) for k in ESSENTIAL)
        and all(canonical(value)==canonical(expected[key]) for key,value in row.items())
        for row,expected in zip(rows,gold)
    )


def update(counter,item,accepted,rows):
    gold=item["fields"]
    observable=safe_for_review(item["observation"].rows,gold)
    counter["documents"]+=1
    counter["usable"]+=observable
    counter["unsafe"]+=not observable
    counter["accepted"]+=accepted
    counter["false_accept"]+=accepted and not observable
    counter["false_reject"]+=not accepted and observable
    counter["slots"]+=sum(len(fields) for fields in gold)
    for index,row in enumerate(rows):
        counter["filled"]+=len(row)
        if index<len(gold):
            counter["covered"]+=len(row)
            counter["wrong"]+=sum(canonical(val)!=canonical(gold[index][k]) for k,val in row.items())
        else:
            counter["wrong"]+=len(row)


def metrics(counter):
    def rate(num,den):
        return round(counter[num]/counter[den],6) if counter[den] else None
    return {**dict(counter),"false_accept_rate":rate("false_accept","unsafe"),
            "false_reject_rate":rate("false_reject","usable"),"coverage":rate("covered","slots"),
            "wrong_fill_rate":rate("wrong","filled")}


def analyze(items,limits):
    summaries=defaultdict(Counter)
    reasons=Counter()
    decisions=Counter()
    errors=Counter()
    details=[]
    for item in items:
        o=item["observation"]
        out=judge(o,limits)
        decisions[out["decision"]]+=1
        reasons.update(out["reason_codes"])
        accepted=out["decision"]=="review"
        for group in ("overall",item["effect"]):
            update(summaries["gated",group],item,accepted,out["rows"])
            prior=o.primary_kind=="medication_bag" and bool(o.rows)
            update(summaries["ungated",group],item,prior,o.rows if prior else [])
        notes=Counter()
        if item["layout"]=="community_cards" and len(o.rows)!=len(item["fields"]):
            notes["card_row_count_mismatch"]+=1
        if len(o.rows)!=len(item["fields"]):
            notes["row_count_mismatch"]+=1
        notes["possible_merged_label_boxes"]+=item["merged"]
        for row_index,(row,evidence) in enumerate(zip(o.rows,o.evidence)):
            for key,value in row.items():
                if row_index<len(item["fields"]) and canonical(value)==canonical(item["fields"][row_index][key]):
                    continue
                if any(i!=row_index and canonical(value)==canonical(gold[key])
                       for i,gold in enumerate(item["fields"])):
                    notes["matches_other_row"]+=1
                if key in ESSENTIAL:
                    indices=evidence[key]
                    if min(item["confidence"][i] for i in indices)>=.90:
                        notes[f"high_confidence_wrong_{key}"]+=1
                        if accepted:
                            notes[f"accepted_wrong_{key}"]+=1
        errors.update(notes)
        details.append({"id":item["id"],"effect":item["effect"],"layout":item["layout"],"image_quality":o.metrics,
                        "primary_classification":o.primary_kind,"secondary_classification":o.secondary_kind,
                        "ungated_rows":o.rows,"source_indices":o.evidence,"outcome":out,
                        "safe_reference":safe_for_review(o.rows,item["fields"]),"error_counts":dict(notes)})
    return {"metrics":{f"{a}/{s}":metrics(v) for (a,s),v in summaries.items()},
            "reasons":dict(reasons),"decisions":dict(decisions),"error_counts":dict(errors),"details":details}


def load_samples(source,cache,split):
    items=[]
    for item in json.loads((source/"manifest.json").read_text()):
        if item["split"]!=split:continue
        jpeg=source/(item["id"]+".jpg")
        if sha256(jpeg.read_bytes()).hexdigest()!=item["sha256"]:
            raise ValueError("Synthetic image does not match manifest")
        a,b=json.loads((cache/(item["id"]+".json")).read_text())
        with Image.open(jpeg) as image:
            o=inspect(image,a,b)
        merged=sum(sum(key in line["text"] for key in KEYS if len(key)>=2
                       and not any(key!=long and key in long and long in line["text"] for long in KEYS))>1
                   for line in a["lines"])
        items.append({**item,"observation":o,"confidence":[line["confidence"] for line in a["lines"]],"merged":merged})
    if not items:
        raise ValueError("Empty split")
    return items


def main():
    p=ArgumentParser()
    p.add_argument("split",choices=("development","validation"))
    p.add_argument("source",type=Path)
    p.add_argument("cache",type=Path)
    p.add_argument("lock",type=Path)
    p.add_argument("report",type=Path)
    a=p.parse_args()
    items=load_samples(a.source,a.cache,a.split)
    fingerprint=sha256((a.source/"manifest.json").read_bytes()).hexdigest()
    rules=sha256(Path(__file__).with_name("quality.py").read_bytes()).hexdigest()
    grid=[]
    if a.split=="development":
        for values in product((330,390,450),(4.,12.,24.),(.4,.5,.6)):
            limits=Limits(*values)
            report=analyze(items,limits)["metrics"]["gated/overall"]
            grid.append({"limits":asdict(limits),"metrics":report})
        # Prefer fewer falsely accepted images, then fewer unnecessarily blocked images.
        selected=min(grid,key=lambda point: (point["metrics"]["false_accept"],
                     point["metrics"]["false_reject"],-point["metrics"]["coverage"],
                     -point["limits"]["minimum_side"],-point["limits"]["sharpness"],-point["limits"]["min_readable"]))
        limits=Limits(**selected["limits"])
        with a.lock.open("x") as out:
            json.dump({"manifest_sha256":fingerprint,"rules_sha256":rules,"limits":asdict(limits)},out,indent=2)
    else:
        lock=json.loads(a.lock.read_text())
        if lock["manifest_sha256"]!=fingerprint or lock["rules_sha256"]!=rules:
            raise ValueError("Data or gate changed since development")
        limits=Limits(**lock["limits"])
    result={"split":a.split,"limits":asdict(limits),**analyze(items,limits)}
    if grid:result["grid"]=grid
    with a.report.open("x") as out:
        json.dump(result,out,ensure_ascii=False,indent=2)
        out.write("\n")


if __name__=="__main__":
    main()
