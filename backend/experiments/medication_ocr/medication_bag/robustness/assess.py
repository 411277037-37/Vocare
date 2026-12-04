"""Separate OCR box/text failures from rule failures, and score fixed pipelines."""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
import json

from backend.experiments.medication_ocr.medication_bag.synthetic_realistic.benchmark import (
    count,report,equal,evaluate_views,
)
from backend.experiments.medication_ocr.medication_bag.robustness.candidate import evaluate, OTHER


def bounds(points):
    xs,ys=zip(*points)
    return min(xs),min(ys),max(xs),max(ys)


def intersects(a,b):
    ar=max((a[2]-a[0])*(a[3]-a[1]),1)
    return max(0,min(a[2],b[2])-max(a[0],b[0]))*max(0,min(a[3],b[3])-max(a[1],b[1]))/ar >= .50


def diagnosis(record, truth):
    c=Counter()
    for region in truth["regions"]:
        b=bounds(region["points"])
        matches=[line for line in record["lines"] if intersects(b,bounds(line["polygon"]))]
        hit=[line for line in matches if equal(line["text"],region["transcription"])]
        c["truth_regions"]+=1
        c["detected_regions"]+=bool(matches)
        c["read_exact"]+=bool(hit)
        c["exact_at_90"]+=any(line["confidence"]>=.9 for line in hit)
    c["boxes"]=len(record["lines"])
    scores=[line["confidence"] for line in record["lines"] if line["text"].strip()]
    return {**c,"confidence_median":median(scores) if scores else None}


def decide(a,b,extra,mode):
    old=evaluate_views(a,b)
    trace=[]
    kind,rows=evaluate(a,evidence=trace)
    if old[0] not in {"unknown","medication_bag"}:
        return old, []
    conflict=any(line["confidence"]>=.75 and OTHER.search(line["text"]) for line in a["lines"]+b["lines"])
    if kind=="medication_bag" and rows and not conflict and old[0] in {"unknown","medication_bag"}:
        return (kind,rows),trace
    if old[0]=="medication_bag" and old[1]:
        return old,[]
    if extra and mode and not conflict:
        trace=[]
        result=evaluate(extra[mode],evidence=trace)
        if result[0]=="medication_bag":
            return result,trace
    return old,[]


def run(root, entries, cache, extras, output, *, sealed=False, mode=None):
    scores=defaultdict(Counter)
    detail=[]
    times=defaultdict(list)
    rss=[]
    for item in entries:
        ident, layout, effect = item
        truth=json.loads((root/"annotations"/f"{ident}.json").read_text())
        gold=[r["fields"] for r in truth["medications"]]
        if sealed:
            extra=json.loads((extras/f"{ident}.json").read_text())
            a,b=extra["primary"],extra["legacy_contrast"]
        else:
            a,b=json.loads((cache/f"{ident}.json").read_text())
            extra=json.loads((extras/f"{ident}.json").read_text()) if extras and (extras/f"{ident}.json").exists() else None
        oracle={"lines":[{"text":r["transcription"],"polygon":r["points"],"confidence":1.0} for r in truth["regions"]]}
        new, sources = decide(a,b,None,None)
        arms={"baseline":evaluate_views(a,b),"geometry":new}
        source_trace={"geometry":sources}
        if extra:
            arms.update({"matched_baseline":arms["baseline"],"matched_geometry":new})
        if extra:
            for name in ([mode] if sealed else ["upscale","contrast_sharp"]):
                if name:
                    arms[name], source_trace[name]=decide(a,b,extra,name)
            for key,seconds in extra["seconds"].items():
                times[key].append(seconds)
            rss.append(extra["maxrss"])
        diag=diagnosis(a,truth)
        if extra:
            diag["preprocessed"]={key:diagnosis(extra[key],truth) for key in ("upscale","contrast_sharp") if key in extra}
        result={name:{"document_type":pair[0],"filled":sum(len(row) for row in pair[1])} for name,pair in arms.items()}
        detail.append({"id":ident,"effect":effect,"layout":layout,"ocr":diag,
                       "oracle": {"document_type":evaluate(oracle)[0],"rows":len(evaluate(oracle)[1])},
                       "results":result,"source_line_indices":source_trace})
        for name,(kind,rows) in arms.items():
            for label in ("overall",layout,effect):
                count(scores[name,label],kind,rows,gold)
    result={"scores":{f"{k[0]}/{k[1]}":report(v) for k,v in scores.items()},
            "details":detail,"timing_median_seconds":{k:median(v) for k,v in times.items()},
            "maxrss_bytes_mac":max(rss,default=None)}
    with output.open("x") as handle:json.dump(result,handle,ensure_ascii=False,indent=2)


def main():
    p=ArgumentParser()
    p.add_argument("root",type=Path)
    p.add_argument("split",choices=("train","val","sealed"))
    p.add_argument("cache",type=Path)
    p.add_argument("extras",type=Path)
    p.add_argument("output",type=Path)
    p.add_argument("--mode",choices=("upscale","contrast_sharp"))
    a=p.parse_args()
    if a.split=="sealed":
        entries=[]
        for path in sorted((a.root/"annotations").glob("*.json")):
            truth=json.loads(path.read_text())
            entries.append((path.stem,truth["layout"],truth["effect"]))
    else:
        manifest=json.loads((a.root/"manifests/dataset.json").read_text())
        entries=[(Path(item["image"]).stem,item["layout"],item["effect"]) for item in manifest["images"]
                 if item["split"]==a.split and item["effect"] in ("clean","blur","low_resolution")]
    run(a.root,entries,a.cache,a.extras,a.output,sealed=a.split=="sealed",mode=a.mode)


if __name__=="__main__":
    main()
