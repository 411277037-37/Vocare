"""Produce review-only medication document drafts from existing PaddleOCR JSON."""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date
import json
from math import hypot
from pathlib import Path
import re

from .recognize_medication_document import EXTRACTORS, compact, corroborate_parallel_bag, extract_image
from ..medication_bag.extract_fields import candidate, parse_lines, rows
from ..medication_list import extract_medication_list as listing
from ..prescription import extract_prescription as rx

FIELDS = ("name", "strength", "dosage", "frequency", "route", "duration", "quantity")
PRESCRIPTION_LABELS = {
    "issued_date": ("開立日期", "處方日期"),
    "prescription_type": ("處方類型", "處方種類"),
    "pickup_count": ("領藥次數", "可領藥次數", "總領藥次數"),
    "picked_up_count": ("已領藥次數", "已領次數"),
    "pickup_window_start": ("可領藥起日", "領藥起日"),
    "pickup_window_end": ("可領藥迄日", "領藥迄日"),
    "planned_pickup_date": ("預定領藥日期", "計畫領藥日期"),
    "actual_pickup_date": ("實際領藥日期", "已領藥日期"),
    "pickup_status": ("領藥狀態",),
}
WINDOW_LABELS = ("可領藥期間", "領藥期間")
BY_LABEL = {label: field for field, labels in PRESCRIPTION_LABELS.items() for label in labels}
LABEL = re.compile(rf"^({'|'.join(sorted((*BY_LABEL, *WINDOW_LABELS), key=len, reverse=True))})(?::(.*))?$")
DATE = re.compile(r"(?:(民國|西元))?(\d{1,4})(?:年|[./-])(\d{1,2})(?:月|[./-])(\d{1,2})日?")
PRESCRIPTION_TYPES = {
    "一般": "general", "一般處方箋": "general",
    "慢性病連續": "chronic_refill", "慢性病連續處方箋": "chronic_refill",
    "慢性病連續處方笺": "chronic_refill", "慢性病連續處方籤": "chronic_refill",
}
PICKUP_STATUS = {"未領藥": "not_collected", "未領": "not_collected",
                 "部分領藥": "partially_collected", "部分領取": "partially_collected",
                 "已領藥": "collected", "已領取": "collected"}


def evidence(lines, indices, view="original"):
    return [{"view": view, "source_line_index": index, "raw_text": lines[index]["text"],
             "polygon": lines[index]["polygon"], "confidence": lines[index]["confidence"]}
            for index in dict.fromkeys(indices)]


def field_draft(field, lines, threshold):
    field = field or {"status": "missing", "value": None}
    status = field["status"]
    options = [
        {"value": item["text"], "confidence": item["confidence"],
         "sources": evidence(lines, item["source_line_indices"])}
        for item in field.get("candidates", [])
    ]
    value = field["value"] if status == "extracted" else None
    # Only a supported original candidate may become a suggested field value.
    # Agreement with the secondary view never promotes a weak candidate.
    if value is not None:
        matched = [item for item in options if compact(item["value"]) == compact(value) and item["sources"]]
        if not matched:
            status, value = "unconfirmed", None
        elif not any(item["confidence"] >= threshold for item in matched):
            status, value = "low_confidence", None
    return {"candidate_value": value, "confirmed_value": None, "confirmation_status": "pending",
            "status": status, "candidates": options}


def normalize_date(text):
    match = DATE.fullmatch(text)
    if match is None:
        return None
    era, year, month, day = match.groups()
    if era == "民國":
        if not 1 <= int(year) <= 999:
            return None
        year = str(int(year) + 1911)
    elif len(year) != 4 or int(year) < 1900:
        return None
    try:
        return date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return None


def normalize_metadata(field, text):
    if field == "prescription_type":
        return PRESCRIPTION_TYPES.get(text)
    if field == "pickup_status":
        return PICKUP_STATUS.get(text)
    if field in {"pickup_count", "picked_up_count"}:
        match = re.fullmatch(r"(\d{1,2})次?", text)
        if match and (field == "picked_up_count" or int(match[1]) > 0):
            return int(match[1])
        return None
    return normalize_date(text)


def prescription_draft(lines, bands, title_indices, threshold, view="original"):
    found = defaultdict(list)
    # Limit document metadata to the heading region. Body rows and footnotes
    # may reference other prescriptions or contain similarly named columns.
    for band in bands:
        if rx.header_for(band) or any(rx.STOP.match(listing.clean(item.text)) for item in band):
            break
        for position, line in enumerate(band):
            text = compact(line.text)
            match = LABEL.fullmatch(text)
            if match is None:
                if line.index in title_indices and text in PRESCRIPTION_TYPES:
                    found["prescription_type"].append((text, (line,)))
                continue
            label, value = match.groups()
            sources = (line,)
            if not value and position + 1 < len(band):
                following = band[position + 1]
                gap = following.left - line.right
                if (0 <= gap <= 2 * min(line.height, following.height)
                        and abs(line.y - following.y) <= .35 * min(line.height, following.height)
                        and not LABEL.fullmatch(compact(following.text))):
                    value = compact(following.text)
                    sources = (line, following)
            if label in WINDOW_LABELS:
                dates = re.split(r"至|到|~|～|–|—", value or "")
                for index, field in enumerate(("pickup_window_start", "pickup_window_end")):
                    found[field].append((dates[index] if len(dates) == 2 else "", sources))
            else:
                found[BY_LABEL[label]].append((value or "", sources))

    result = {}
    for field in PRESCRIPTION_LABELS:
        values = [(normalize_metadata(field, text), candidate(text, *sources))
                  for text, sources in found[field]]
        known = {value for value, _ in values if value is not None}
        status, proposed = "missing", None
        if len(known) > 1:
            status = "conflict"
        elif values and (not known or any(value is None for value, _ in values)):
            status = "unconfirmed"
        elif known:
            if any(item["confidence"] >= threshold for _, item in values):
                status = "extracted"
                proposed, = known
            else:
                status = "low_confidence"
        result[field] = {
            "candidate_value": proposed, "confirmed_value": None, "confirmation_status": "pending",
            "status": status,
            "candidates": [{"value": value, "ocr_value": item["text"], "confidence": item["confidence"],
                            "sources": evidence(lines, item["source_line_indices"], view)} for value, item in values],
        }

    return result


def check_pickup_consistency(result):
    start, end = (result[key]["candidate_value"] for key in ("pickup_window_start", "pickup_window_end"))
    planned = result["planned_pickup_date"]["candidate_value"]
    total, picked_up = (result[key]["candidate_value"] for key in ("pickup_count", "picked_up_count"))
    if start and end and start > end:
        for key in ("pickup_window_start", "pickup_window_end"):
            result[key].update(candidate_value=None, status="conflict")
        if planned is not None:
            result["planned_pickup_date"].update(candidate_value=None, status="conflict")
    elif planned and ((start and planned < start) or (end and planned > end)):
        result["planned_pickup_date"].update(candidate_value=None, status="conflict")
    if total is not None and picked_up is not None and picked_up > total:
        for key in ("pickup_count", "picked_up_count"):
            result[key].update(candidate_value=None, status="conflict")
    status = result["pickup_status"]["candidate_value"]
    actual = result["actual_pickup_date"]["candidate_value"]
    incompatible = set()
    if status == "not_collected":
        if picked_up:
            incompatible.add("picked_up_count")
        if actual:
            incompatible.add("actual_pickup_date")
    elif status in {"collected", "partially_collected"} and picked_up == 0:
        incompatible.add("picked_up_count")
    if incompatible:
        for key in incompatible | {"pickup_status"}:
            result[key].update(candidate_value=None, status="conflict")


def row_position(row, lines):
    indices = {index for item in row.get("name", {}).get("candidates", [])
               for index in item["source_line_indices"]}
    if not indices:
        return None
    polygon = max((lines[index]["polygon"] for index in indices), key=lambda points: sum(y for _, y in points))
    return (sum(x for x, _ in polygon) / 4, sum(y for _, y in polygon) / 4,
            max(y for _, y in polygon) - min(y for _, y in polygon))


def reconcile_views(drafts, raw_rows, lines, second):
    other_rows = second["medications"]
    other_lines = second["lines"]
    primary_positions = [row_position(row, lines) for row in raw_rows]
    secondary_positions = [row_position(row, other_lines) for row in other_rows]
    matches, reverse = defaultdict(list), defaultdict(list)
    for i, left in enumerate(primary_positions):
        if left is None:
            continue
        for j, right in enumerate(secondary_positions):
            if right is not None and hypot(left[0] - right[0], left[1] - right[1]) <= min(left[2], right[2]):
                matches[i].append(j)
                reverse[j].append(i)
    for i, row in enumerate(drafts):
        if len(matches[i]) != 1 or len(reverse[matches[i][0]]) != 1:
            continue
        peer = other_rows[matches[i][0]]
        for key, field in row["fields"].items():
            other = peer.get(key, {})
            for option in other.get("candidates", []):
                item = {"value": option["text"], "confidence": option["confidence"],
                        "sources": evidence(other_lines, option["source_line_indices"], "corroborating")}
                if item not in field["candidates"]:
                    field["candidates"].append(item)
            proposed = field["candidate_value"]
            if proposed is not None and any(
                compact(proposed).casefold() != compact(option["text"]).casefold()
                for option in other.get("candidates", [])
            ):
                field.update(candidate_value=None, status="conflict")


def medication_rows(result, lines, bands, threshold, second=None):
    drafts = [{"row_id": index, "fields": {
        field: field_draft(row.get(field), lines, threshold) for field in FIELDS
    }} for index, row in enumerate(result["medications"], 1)]
    if second is not None and second["document_type"] == result["document_type"]:
        reconcile_views(drafts, result["medications"], lines, second)
    shared_headers = {line.index for band in bands if rx.header_for(band) or listing.header_for(band)
                      for line in band if compact(line.text) in rx.LAYOUT_LABELS}
    shared_headers.update(line.index for band in bands for line in band
                          if rx.GLOBAL_DAYS.fullmatch(listing.clean(line.text)))
    owners = defaultdict(set)
    for row in drafts:
        for field in row["fields"].values():
            for item in field["candidates"]:
                for source in item["sources"]:
                    index = source["source_line_index"]
                    if source["view"] == "original" and index not in shared_headers:
                        owners[index].add(row["row_id"])
    for row in drafts:
        for field in row["fields"].values():
            if any(source["view"] == "original" and len(owners[source["source_line_index"]]) > 1
                   for option in field["candidates"] for source in option["sources"]):
                field.update(candidate_value=None, status="row_unverified")
        if row["fields"]["name"]["candidate_value"] is None:
            for field in row["fields"].values():
                if field["candidate_value"] is not None:
                    field.update(candidate_value=None, status="row_unverified")
    return drafts


def build_draft(image, *, second_view=None, threshold=.90):
    if not 0 <= threshold <= 1:
        raise ValueError("Expected confidence threshold in [0, 1]")
    if second_view is not None and image["image"] != second_view["image"]:
        raise ValueError("The two OCR views must refer to the same image")
    result = extract_image(image, threshold, allow_parallel=second_view is not None)
    second = extract_image(second_view, threshold, allow_parallel=True) if second_view is not None else None
    lines = image["lines"]
    corroborating_lines = second["lines"] if second is not None else []
    if second is not None and result.get("parallel_labels"):
        corroborate_parallel_bag(result, second)
    bands = rows(parse_lines(lines))
    kind = result["document_type"]
    classification = result["classification_source_line_indices"]
    classification_sources = evidence(lines, classification)
    reason = result["classification_reason"]
    if second is not None:
        classification_sources += evidence(second["lines"], second["classification_source_line_indices"],
                                           "corroborating")
        if kind != "unknown" and second["document_type"] not in (kind, "unknown"):
            kind = "unknown"
            reason = "conflicting_ocr_views"
    purpose = ("pickup_management" if kind == "prescription"
               else "medication_management" if kind in EXTRACTORS else None)
    metadata = prescription_draft(lines, bands, set(classification), threshold) if kind == "prescription" else None
    if metadata is not None:
        if second is not None and second["document_type"] == kind:
            alternate_metadata = prescription_draft(
                corroborating_lines, rows(parse_lines(corroborating_lines)),
                set(second["classification_source_line_indices"]), threshold, "corroborating")
            for key, field in metadata.items():
                alternatives = alternate_metadata[key]["candidates"]
                field["candidates"].extend(alternatives)
                proposed = field["candidate_value"]
                if proposed is not None and any(option["value"] not in (None, proposed) for option in alternatives):
                    field.update(candidate_value=None, status="conflict")
        check_pickup_consistency(metadata)
    drafts = medication_rows(result, lines, bands, threshold, second) if kind in EXTRACTORS else []
    used = set(classification)
    for fields in [row["fields"] for row in drafts] + ([metadata] if metadata else []):
        used.update(source["source_line_index"] for field in fields.values() for option in field["candidates"]
                    for source in option["sources"] if source["view"] == "original")
    return {
        "schema_version": 1,
        "image": image["image"],
        "document_type": kind,
        "classification": {"reason": reason, "sources": classification_sources},
        "suggested_purpose": purpose,
        "confirmed_purpose": None,
        "requires_confirmation": True,
        "manual_entry_allowed": True,
        "medications": drafts,
        "prescription": metadata,
        "warnings": result.get("warnings", []),
        "ocr_lines": evidence(lines, range(len(lines))),
        "corroborating_ocr_lines": evidence(corroborating_lines, range(len(corroborating_lines)), "corroborating"),
        "unassigned_source_line_indices": sorted(set(range(len(lines))) - used),
    }


def image_map(data):
    images = data["images"]
    result = {image["image"]: image for image in images}
    if len(result) != len(images):
        raise ValueError("Duplicate image names in OCR input")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ocr_json", type=Path)
    parser.add_argument("--corroborating-ocr", type=Path)
    parser.add_argument("--threshold", type=float, default=.90)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        images = image_map(json.loads(args.ocr_json.read_text(encoding="utf-8")))
        secondary = {}
        if args.corroborating_ocr:
            secondary = image_map(json.loads(args.corroborating_ocr.read_text(encoding="utf-8")))
            if images.keys() != secondary.keys():
                raise ValueError("Corroborating OCR must match the original image names")
        data = {"confidence_threshold": args.threshold, "drafts": [
            build_draft(image, second_view=secondary.get(name), threshold=args.threshold)
            for name, image in images.items()
        ]}
        encoded = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
        with args.output.open("x", encoding="utf-8") as target:
            target.write(encoded + "\n")
    except (ValueError, KeyError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
