"""Keep capture defects separate from parsing failures."""
from backend.experiments.medication_ocr.medication_bag.capture_quality.quality import (
    ESSENTIAL, canonical, response,
)
from backend.experiments.medication_ocr.medication_bag.row_recovery.recover import recover


def judge_recovered(o,a,b,limits):
    k1,rows,src,issues1=recover(a)
    k2,other,src2,issues2=recover(b)
    blocking=set(issues1+issues2)-{"optional_box_unassigned"}
    m=o.metrics
    capture=[]
    if min(m["width"],m["height"])<limits.minimum_side:
        capture.append("low_resolution")
    if m["laplacian_variance"]<limits.sharpness:
        capture.append("blur")
    if m["edge_text"]:
        capture.append("crop_suspected")
    if o.cross_document or {k1,k2}-{"medication_bag","unknown"}:
        out=response("unreliable",["unsupported_or_conflicting_document"])
    elif capture:
        out=response("retake",capture)
    elif blocking:
        out=response("unreliable",sorted(blocking))
    elif {k1,k2}!={"medication_bag"}:
        out=response("unreliable",["classification_unconfirmed"])
    elif not rows or len(rows)!=len(other) or len(src)!=len(rows) or len(src2)!=len(rows):
        out=response("unreliable",["row_count_unverified"])
    else:
        issues=set()
        for view_rows,sources in ((rows,src),(other,src2)):
            used=set()
            for row,origin in zip(view_rows,sources):
                if not all(row.get(key) and origin.get(key) for key in ESSENTIAL):
                    issues.add("essential_evidence_missing")
                ids={i for entry in origin.values() for i in entry[-1:]}
                if used & ids:
                    issues.add("row_evidence_overlap")
                used.update(ids)
        if any(canonical(row.get(key))!=canonical(peer.get(key))
               for row,peer in zip(rows,other) for key in ESSENTIAL) or any(
               canonical(v)!=canonical(peer[k]) for row,peer in zip(rows,other) for k,v in row.items() if k in peer):
            issues.add("field_conflict")
        out=response("unreliable",sorted(issues)) if issues else response("review",[],rows,src)
    return out,(k1,rows),issues1
