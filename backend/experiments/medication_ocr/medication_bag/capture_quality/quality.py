"""Conservative, offline capture gate. A positive result still requires human review."""
from dataclasses import dataclass
from statistics import median

import numpy as np
from PIL import Image, ImageOps

from backend.experiments.medication_ocr.common.recognize_medication_document import compact
from backend.experiments.medication_ocr.medication_bag.robustness.candidate import OTHER, evaluate

MESSAGES = {
    "review": "請逐列核對藥名與每次劑量，再確認其他欄位。",
    "retake": "照片文字不夠清楚，請重新拍攝。請讓整個藥袋入鏡，靠近一點並拿穩手機。",
    "unreliable": "這張照片的藥名或劑量無法可靠辨識。請核對原藥袋，或改用手動輸入。",
}
RETAKE = {"blur", "low_resolution", "crop_suspected", "no_readable_text"}
ESSENTIAL = ("name", "dosage")


@dataclass(frozen=True)
class Limits:
    minimum_side: int = 390
    sharpness: float = 12.
    min_readable: float = .50


@dataclass
class Observation:
    metrics: dict
    primary_kind: str
    secondary_kind: str
    rows: list
    secondary_rows: list
    evidence: list
    secondary_evidence: list
    cross_document: bool


def canonical(value):
    return compact(value or "").casefold()


def inspect(image, primary, secondary):
    width,height=image.size
    mono=ImageOps.grayscale(image)
    scale=min(1., 800/max(width,height))
    if scale<1:
        mono=mono.resize((max(1,round(width*scale)),max(1,round(height*scale))),Image.Resampling.BILINEAR)
    plane=np.asarray(mono,dtype=np.float32)
    core=plane[1:-1,1:-1]
    residual=plane[:-2,1:-1]+plane[2:,1:-1]+plane[1:-1,:-2]+plane[1:-1,2:]-4*core
    sharpness=float(residual.var()) if residual.size else 0.
    lines=[r for r in primary["lines"] if r["text"].strip()]
    confidence=[line["confidence"] for line in lines]
    readable=sum(c>=.90 for c in confidence)
    def touching(line):
        pts=line["polygon"]
        return any(x<=width*.014 or x>=width*.986 or y<=height*.014 or y>=height*.986 for x,y in pts)
    # Edge text is stronger evidence than a white corner alone. A missing title
    # plus paper-colored edges can identify a tight crop without edge text.
    margin=max(1,min(plane.shape)//25)
    edges=np.concatenate((plane[:margin].ravel(),plane[-margin:].ravel(),
                          plane[:,:margin].ravel(),plane[:,-margin:].ravel()))
    crop_edge=int(np.median(edges))>=220
    evidence,second_evidence=[],[]
    first,rows=evaluate(primary,evidence=evidence)
    second,other=evaluate(secondary,evidence=second_evidence)
    metrics={"width":width,"height":height,"laplacian_variance":round(sharpness,3),
             "box_count":len(primary["lines"]),"nonempty_count":len(lines),"readable_90":readable,
             "readable_ratio":readable/max(len(lines),1),"ocr_confidence_median":median(confidence) if lines else None,
             "edge_text":sum(touching(line) for line in lines if line["confidence"]>=.75),
             "paper_at_edges":crop_edge}
    cross_document=any(line["confidence"]>=.75 and OTHER.search(compact(line["text"]))
                       for line in primary["lines"]+secondary["lines"])
    return Observation(metrics,first,second,rows,other,evidence,second_evidence,cross_document)


def judge(observation,limits):
    o=observation
    metrics=o.metrics
    reasons=[]
    if min(metrics["width"],metrics["height"])<limits.minimum_side:
        reasons.append("low_resolution")
    if metrics["laplacian_variance"]<limits.sharpness:
        reasons.append("blur")
    if metrics["edge_text"] or (metrics["paper_at_edges"] and o.primary_kind=="unknown"):
        reasons.append("crop_suspected")
    if metrics["readable_ratio"]<limits.min_readable:
        reasons.append("no_readable_text")
    kinds={o.primary_kind,o.secondary_kind}
    if o.cross_document or kinds-{"medication_bag","unknown"}:
        return response("unreliable", ["unsupported_or_conflicting_document",*reasons])
    if reasons:
        return response("retake",reasons)
    if kinds!={"medication_bag"}:
        return response("unreliable",["classification_unconfirmed"])
    if not o.rows or len(o.rows)!=len(o.secondary_rows):
        return response("unreliable",["row_count_unverified"])
    if any(not all(row.get(key) and source.get(key) for key in ESSENTIAL)
           for row,source in zip(o.rows,o.evidence)) or len(o.evidence)!=len(o.rows):
        return response("unreliable",["essential_evidence_missing"])
    if len(o.secondary_evidence)!=len(o.rows):
        return response("unreliable",["secondary_evidence_missing"])
    for a,b,source in zip(o.rows,o.secondary_rows,o.secondary_evidence):
        if not all(source.get(k) for k in ESSENTIAL):
            return response("unreliable",["secondary_evidence_missing"])
        if any(canonical(a[k])!=canonical(b.get(k)) for k in ESSENTIAL):
            return response("unreliable",["critical_fields_disagree"])
        if any(canonical(val)!=canonical(b[k]) for k,val in a.items() if k in b):
            return response("unreliable",["field_conflict"])
    # Shared line ownership across rows cannot corroborate a pair.
    for evidence in (o.evidence,o.secondary_evidence):
        seen=set()
        for row in evidence:
            ids={ix for key in ESSENTIAL for ix in row[key][-1:]}
            if seen & ids or len(ids)!=len(ESSENTIAL):
                return response("unreliable",["row_evidence_overlap"])
            seen.update(ids)
    return response("review",[],o.rows,o.evidence)


def response(decision,reasons,rows=None,evidence=None):
    return {"decision":decision,"reason_codes":reasons,"message":MESSAGES[decision],
            "rows":rows or [],"source_indices":evidence or [],"manual_entry_available":True,
            "human_confirmation_required":True,"creates_reminder":False}


def main():
    """Inspect a local photo and its two cached OCR views."""
    from argparse import ArgumentParser
    import json
    from pathlib import Path

    p=ArgumentParser(description=__doc__)
    p.add_argument("image",type=Path)
    p.add_argument("ocr_json",type=Path)
    p.add_argument("lock",type=Path)
    args=p.parse_args()
    a,b=json.loads(args.ocr_json.read_text())
    limits=Limits(**json.loads(args.lock.read_text())["limits"])
    with Image.open(args.image) as image:
        result=inspect(image,a,b)
    print(json.dumps({"image_quality":result.metrics,**judge(result,limits)},ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
