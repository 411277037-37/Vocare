"""Experimental row recovery using explicit text boundaries and conservative ownership."""
from collections import defaultdict
import re
from statistics import median

from backend.experiments.medication_ocr.common.recognize_medication_document import compact
from backend.experiments.medication_ocr.medication_bag.robustness.candidate import (
    KEYS, LABEL, OTHER, TITLE, evaluate, geometry, valid,
)

CUTOFF = .90
EMBEDDED = re.compile(r"(?:" + "|".join(sorted(KEYS,key=len,reverse=True)) + r")\s*[:：]")
SEPARATOR = re.compile(r"\s*[｜|；;!！]\s*")


def parts(text):
    """Use known label-plus-colon boundaries without guessing missing values."""
    markers=list(EMBEDDED.finditer(text))
    if len(markers)<=1:
        match=LABEL.fullmatch(text)
        return [(KEYS[match[1]],(match[2] or "").strip())] if match else []
    if markers[0].start()!=0:
        return []
    entries=[]
    for i,marker in enumerate(markers):
        end=markers[i+1].start() if i+1<len(markers) else len(text)
        label=marker.group().rstrip(":：").strip()
        key=KEYS[label]
        segment=text[marker.end():end].strip()
        if i+1<len(markers):
            # Confused pipe glyphs are accepted for typed fields only,
            # when the complete preceding value already passes its grammar.
            # A digit or 一 in a name may genuinely be part of its text.
            if segment[-1:] in {"|","｜",";","；","!","！"}:
                segment=segment[:-1].rstrip()
            elif segment[-1:] in {"1","一","I","l"} and key!="name" and valid(key,segment[:-1].rstrip()):
                segment=segment[:-1].rstrip()
            else:
                return []
        entries.append((key,segment))
    if len({key for key,_ in entries})!=len(entries) or any(not value for _,value in entries):
        return []
    return entries


def recover(view):
    old_sources=[]
    old_type,old_rows=evaluate(view,evidence=old_sources)
    boxes=geometry(view["lines"])
    parsed={box[0]:parts(box[1]) for box in boxes}
    anchors=[box for box in boxes if (label:=LABEL.match(box[1])) and KEYS[label[1]]=="name"]
    headers=[box for box in boxes if anchors and box[5]<min(a[5] for a in anchors)]
    if (not anchors or old_type not in {"unknown","medication_bag"}
            or any(box[2]>=.75 and OTHER.search(compact(box[1])) for box in headers)
            or not any(box[2]>=CUTOFF and TITLE.fullmatch(compact(box[1])) for box in headers)):
        return old_type,old_rows,old_sources,["nonbag_or_heading_unconfirmed"]
    # Specialized path needs an inline name. A plain table and split-name
    # layouts retain the existing extractor rather than changing row semantics.
    if all(not LABEL.match(box[1])[2] for box in anchors):
        return old_type,old_rows,old_sources,[]
    if any(box[2]<CUTOFF or not valid("name",dict(parsed[box[0]]).get("name",""))
           for box in anchors):
        return old_type,[],[],["unverified_row_anchor"]
    available={k for box in boxes if box[2]>=CUTOFF for k,_ in parsed[box[0]]}
    if not {"name","dosage","frequency"}<=available:
        return old_type,old_rows,old_sources,["required_label_evidence_missing"]

    h=median(a[6] for a in anchors)
    columns=[]
    for a in sorted(anchors,key=lambda box:box[3]):
        if not columns or a[3]-columns[-1][0][3]>6*h:
            columns.append([])
        columns[-1].append(a)
    rows,sources,issues=[],[],[]
    for col,group in enumerate(columns):
        group.sort(key=lambda box:box[5])
        left=min(box[3] for box in group)-h
        right=min(box[3] for box in columns[col+1])-.2*h if col+1<len(columns) else float("inf")
        for index,anchor in enumerate(group):
            y0=anchor[5]-.65*h
            y1=group[index+1][5]-.65*h if index+1<len(group) else float("inf")
            owned=[box for box in boxes if left<=box[3]<right and y0<=box[5]<y1]
            values=defaultdict(list)
            for box in owned:
                fields=parsed[box[0]]
                if box[4]>=right and fields:
                    keyset={key for key,_ in fields}
                    issues.append("box_crosses_column_boundary" if keyset & {"name","dosage"}
                                  else "optional_box_unassigned")
                    continue
                if box[2]<CUTOFF:
                    continue
                if not fields:
                    markers=list(EMBEDDED.finditer(box[1]))
                    if (len(SEPARATOR.split(box[1]))>1 or len(markers)>1) and LABEL.match(box[1]):
                        keys={KEYS[marker.group().rstrip(":：").strip()] for marker in markers}
                        issue=("optional_box_unassigned" if len(keys)>1 and keys <= {"strength","route","duration","quantity","frequency"}
                               else "ambiguous_merged_box")
                        issues.append(issue)
                    continue
                for key,value in fields:
                    if value and valid(key,value) and not LABEL.fullmatch(value) and not EMBEDDED.search(value):
                        values[key].append((value,[box[0]]))
                    elif value and key in {"name","dosage"}:
                        issues.append("implausible_critical_value")
            selected={key:pairs[0] for key,pairs in values.items() if len(pairs)==1}
            if any(len(pairs)>1 for pairs in values.values()):
                issues.append("field_conflict")
            if anchor[2]<CUTOFF or "name" not in selected:
                issues.append("unverified_row_anchor")
                continue
            rows.append({key:val for key,(val,_) in selected.items()})
            sources.append({key:source for key,(_,source) in selected.items()})
    if len(rows)!=len(anchors):
        return "medication_bag",[],[],issues+["row_count_unverified"]
    return "medication_bag",rows,sources,issues
