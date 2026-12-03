"""Route OCR JSON to the existing medication extractors with conservative evidence."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from math import hypot
from pathlib import Path
import re
from statistics import median
from collections import Counter

from backend.experiments.medication_ocr.medication_bag import extract_fields as bag
from backend.experiments.medication_ocr.medication_list import extract_medication_list as listing
from backend.experiments.medication_ocr.prescription import extract_prescription as rx

EXTRACTORS = {"medication_bag": bag, "medication_list": listing, "prescription": rx}
TITLE_TERMS = {"處方箋", "電子處方箋", "門診處方箋", "慢性病連續處方箋",
               "用藥清單", "藥物清單", "藥品清單", "藥袋", "合成藥袋", "收據", "門診費用明細"}
JOINABLE = TITLE_TERMS | set(listing.BY_LABEL) | set(rx.LAYOUT_LABELS)
BAG_HEADING = re.compile(r"(?:合成|示範|用藥)?藥袋(?:[|｜:：](?:僅供辨識測試|教學示例))?")
LIST_HEADING = re.compile(r"(?:用藥|藥品|藥物)清單|藥單")
RECEIPT_HEADING = re.compile(r"(?:門診|醫療|門診費用明細)?收據|門診費用明細")
RX_FRAGMENT = re.compile(r"處方[箋籤笺線]")
POSITIVE_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?")


def compact(text: str) -> str:
    return "".join(listing.clean(text).split())


def merged_record(records, left, right, text):
    a, b = records[left.index], records[right.index]
    return {
        "text": text,
        "polygon": [a["polygon"][0], b["polygon"][1], b["polygon"][2], a["polygon"][3]],
        "confidence": min(a["confidence"], b["confidence"]),
    }


def adjacent(left, right, overlap=0, max_gap=.65):
    return (-overlap * min(left.height, right.height) <= right.left - left.right
            <= min(left.height, right.height) * max_gap
            and abs(left.y - right.y) <= min(left.height, right.height) * .35)


def combine(records, resolve, *, overlap=0, max_gap=.65):
    """Combine at most one disjoint pair per token, keeping original indices."""
    replacements, omitted = {}, set()
    for band in bag.rows(bag.parse_lines(records)):
        for left, right in zip(band, band[1:]):
            if left.index in omitted or not adjacent(left, right, overlap, max_gap):
                continue
            text = resolve(left, right)
            if text is not None:
                replacements[left.index] = (merged_record(records, left, right, text),
                                            (left.index, right.index))
                omitted.add(right.index)
    pairs = [replacements.get(index, (record, (index,))) for index, record in enumerate(records)
             if index not in omitted]
    return [record for record, _ in pairs], [indices for _, indices in pairs]


def join_labels(records):
    def resolve(left, right):
        a, b = compact(left.text), compact(right.text)
        joined = a + b
        if a and b and joined in JOINABLE and a not in JOINABLE and b not in JOINABLE:
            return joined
        if a and b and rx.RX_TITLE.fullmatch(joined) and not (
            rx.RX_TITLE.fullmatch(a) or rx.RX_TITLE.fullmatch(b)
        ):
            return joined
        return None
    return combine(records, resolve, overlap=.45)


def first_headers(bands, detector):
    return next(((band, result) for band in bands if (result := detector(band))),
                ([], {}))


def remove_header_noise(records, source):
    omitted = set()
    for band in bag.rows(bag.parse_lines(records)):
        labels = [line for line in band if compact(line.text) in listing.BY_LABEL]
        if not listing.header_for(labels):
            continue
        # Keep raw OCR, but don't let a small low-score duplicate printed
        # inside an otherwise complete header invalidate that table.
        for line in band:
            if line.confidence >= .45 or line in labels:
                continue
            if any(header.left <= line.left <= line.right <= header.right
                   and line.height <= header.height * .55 for header in labels):
                omitted.add(line.index)
    retained = [(record, source[index]) for index, record in enumerate(records) if index not in omitted]
    return [record for record, _ in retained], [indices for _, indices in retained]


def classify(records, threshold):
    bands = bag.rows(bag.parse_lines(records))
    rx_band, _ = first_headers(bands, rx.header_for)
    list_band, list_headers = first_headers(bands, listing.header_for)
    # The title region ends at the earliest table or named bag section.
    boundaries = [band[0].y for band in (rx_band, list_band) if band]
    boundaries.extend(line.y for band in bands for line in band
                      if bag.split_label(line.text)[0] == "name" or bag.USE_LABEL.fullmatch(line.text))
    stop = min(boundaries, default=float("inf"))
    title = [line for band in bands for line in band if line.y < stop
             and line.confidence >= min(threshold, .75)]
    receipt = [line.index for line in title if RECEIPT_HEADING.fullmatch(compact(line.text).strip("[]【】:"))]
    rx_like = [line.index for line in title if RX_FRAGMENT.search(compact(line.text))]
    majority_bag = [line.index for line in title if BAG_HEADING.fullmatch(compact(line.text))]
    majority_list = [line.index for line in title if LIST_HEADING.fullmatch(compact(line.text))]
    if sum(bool(group) for group in (receipt, rx_like, majority_bag, majority_list)) > 1:
        return "unknown", sorted(receipt + rx_like + majority_bag + majority_list), "conflicting_document_titles"
    if receipt:
        return "receipt_detail", receipt, "receipt_header"
    rx_type, evidence = rx.classify(bands, threshold)
    if rx_type == "prescription" and not (majority_bag or majority_list):
        return rx_type, evidence, "prescription_title_and_table"
    if rx_like or rx_type == "receipt_detail":
        return "unknown", rx_like or evidence, "uncertain_prescription_or_mixed_content"
    titles_at_threshold = {line.index for line in title if line.confidence >= threshold}
    if (list_headers and majority_list and titles_at_threshold.intersection(majority_list)
        and all(list_headers[field].confidence >= threshold for field in listing.REQUIRED_FIELDS)):
        return ("medication_list", sorted(set(majority_list) | {line.index for line in list_headers.values()}),
                "medication_list_title_and_table")
    if majority_bag and titles_at_threshold.intersection(majority_bag) and not list_headers:
        anchors = [line for band in bands for line in band if line.confidence >= threshold
                   and (bag.split_label(line.text)[0] is not None or bag.USE_LABEL.fullmatch(line.text))]
        if any(bag.split_label(line.text)[0] == "name" for line in anchors) and any(
            bag.split_label(line.text)[0] in {"dosage", "frequency"} or bag.USE_LABEL.fullmatch(line.text)
            for line in anchors
        ):
            return ("medication_bag", sorted(set(majority_bag) | {line.index for line in anchors}),
                    "medication_bag_title_and_labels")
    return "unknown", sorted(majority_bag + majority_list), "insufficient_document_evidence"


def join_table_cells(records, kind, threshold):
    if kind not in {"medication_list", "prescription"}:
        return records, [(index,) for index in range(len(records))]
    module = EXTRACTORS[kind]
    # Scope each pair to its own table, including pages with repeated headers.
    layouts = {}
    spans = []
    for band in bag.rows(bag.parse_lines(records)):
        header = module.header_for(band)
        if header:
            spans = module.column_spans(header)
        elif any(module.STOP.match(line.text) for line in band):
            spans = []
        else:
            layouts.update((line.index, spans) for line in band if spans)

    def resolve(left, right):
        spans = layouts.get(left.index, [])
        if not spans or layouts.get(right.index) is not spans:
            return None
        text_a, text_b = listing.clean(left.text), listing.clean(right.text)
        for column, (field, header, start, end) in enumerate(spans):
            if not (start <= left.left < end and start <= right.left < end):
                continue
            if field in {"dosage", "quantity"} and right.right < end and POSITIVE_NUMBER.fullmatch(text_a):
                joined = f"{text_a} {text_b}"
                if module.value_is_valid(field, joined):
                    return joined
            if (adjacent(left, right) and column + 1 < len(spans)
                    and min(left.confidence, right.confidence, header.confidence) >= threshold):
                # Tagged cells may be cut in two inside the same physical
                # span. Validate both labels and values before joining.
                first, second = rx.TAG.match(text_a), rx.TAG.match(text_b)
                next_field, next_header, _, next_end = spans[column+1]
                if (first and second and rx.BY_LABEL[first[1]] == field and rx.BY_LABEL[second[1]] == next_field
                        and next_header.confidence >= threshold and right.right < next_end
                        and module.value_is_valid(field, text_a[first.end():])
                        and module.value_is_valid(next_field, text_b[second.end():])):
                    return f"{text_a} {text_b}"
            break
        return None

    return combine(records, resolve, max_gap=1.0)


def original_indices(indices, mapping):
    return list(dict.fromkeys(source for index in indices for source in mapping[index]))


def legacy_extract(image, threshold):
    """Comparison only: probe the old standalone entries with fixed precedence."""
    old_rx = rx.extract_image(image, threshold)
    if old_rx["document_type"] in {"prescription", "receipt_detail"}:
        return old_rx
    if any(listing.TITLE.match(compact(line["text"])) for line in image["lines"]):
        return listing.extract_image(image, threshold)
    result = bag.extract_image(image, threshold)
    recognized_bag = (old_rx["document_type"] == "medication_bag" or
                      any(row["name"]["value"] for row in result["medications"]))
    kind = "medication_bag" if recognized_bag else "unknown"
    return {**result, "document_type": kind}


def extract_image(image, threshold=.90, *, allow_parallel=False):
    labels, original = remove_header_noise(*join_labels(image["lines"]))
    kind, evidence, reason = classify(labels, threshold)
    if kind not in EXTRACTORS:
        return {**image, "document_type": kind, "requires_review": True, "medications": [],
                "classification_source_line_indices": original_indices(evidence, original),
                "classification_reason": reason,
                "unassigned_line_indices": sorted(set(range(len(image["lines"]))) -
                                                  set(original_indices(evidence, original)))}
    records, trace = join_table_cells(labels, kind, threshold)
    mapping = [tuple(original_indices(indices, original)) for indices in trace]
    options = {"allow_parallel": allow_parallel} if kind == "medication_bag" else {}
    extracted = EXTRACTORS[kind].extract_image({**image, "lines": records}, threshold, **options)
    rows = deepcopy(extracted["medications"])
    for row in rows:
        for field, value in row.items():
            for item in value["candidates"]:
                item["source_line_indices"] = original_indices(item["source_line_indices"], mapping)
            if field != "name" and row["name"]["value"] is None and value["value"] is not None:
                value.update(value=None, status="unconfirmed")
    evidence = original_indices(evidence, original)
    used = set(evidence) | {index for row in rows for value in row.values()
                            for item in value["candidates"] for index in item["source_line_indices"]}
    return {**extracted, "lines": image["lines"], "document_type": kind, "medications": rows,
            "classification_source_line_indices": evidence, "classification_reason": reason,
            "unassigned_line_indices": sorted(set(range(len(image["lines"]))) - used)}


def corroborate_list_amounts(primary, secondary):
    """Recover a low-score amount only when a second view agrees on its text and row."""
    if any(item["document_type"] != "medication_list" for item in (primary, secondary)):
        return

    def identity(row):
        return compact(row["name"]["value"] or "").casefold()

    def possible_names(rows):
        return Counter(name for row in rows for name in {
            compact(item["text"]).casefold() for item in row["name"]["candidates"]
        })

    def position(item, lines):
        polygons = [lines[index]["polygon"] for index in item["source_line_indices"]]
        # The first candidate source is often a column label. Read the
        # latest source in page order, which belongs to the table body.
        polygon = max(polygons, key=lambda points: sum(y for _, y in points))
        return (median(x for x, _ in polygon), median(y for _, y in polygon),
                max(y for _, y in polygon) - min(y for _, y in polygon))

    def same_location(left, right):
        ax, ay, ah = position(left, primary["lines"])
        bx, by, bh = position(right, secondary["lines"])
        return hypot(ax - bx, ay - by) <= max(ah, bh)

    primary_counts = possible_names(primary["medications"])
    secondary_counts = possible_names(secondary["medications"])
    peers = {identity(row): row for row in secondary["medications"]
             if identity(row) and secondary_counts[identity(row)] == 1}
    for row in primary["medications"]:
        name = identity(row)
        if primary_counts[name] != 1 or name not in peers:
            continue
        peer = peers[name]
        for field in ("dosage", "quantity"):
            result, other = row[field], peer[field]
            # A second view must agree on at least two other confirmed cells
            # in addition to the independently located unique row name.
            anchors_agree = all(
                row[key]["value"] and peer[key]["value"]
                and compact(row[key]["value"]).casefold() == compact(peer[key]["value"]).casefold()
                for key in ("strength", "frequency")
            )
            if result["status"] != "low_confidence" or not other["value"] or not anchors_agree:
                continue
            target = compact(other["value"]).casefold()
            references = [item for item in other["candidates"]
                          if compact(item["text"]).casefold() == target]
            candidates = [
                item for item in result["candidates"]
                if compact(item["text"]).casefold() == target
                and any(same_location(item, reference) for reference in references)
            ]
            if candidates:
                result.update(value=candidates[0]["text"], status="extracted",
                              corroborating_candidates=other["candidates"])


def extract_with_second_view(image, second_view, threshold):
    primary = extract_image(image, threshold, allow_parallel=second_view is not None)
    if second_view is not None:
        secondary = extract_image(second_view, threshold, allow_parallel=True)
        corroborate_list_amounts(primary, secondary)
        if primary.get("parallel_labels"):
            corroborate_parallel_bag(primary, secondary)
        primary["corroborating_lines"] = second_view["lines"]
    return primary


def corroborate_parallel_bag(primary, secondary):
    def signature(row):
        return tuple(compact(row[field]["value"] or "").casefold()
                     for field in ("name", "dosage", "frequency"))

    peers = (Counter(map(signature, secondary["medications"]))
             if secondary.get("parallel_labels") else Counter())
    signatures = Counter(map(signature, primary["medications"]))
    if peers != signatures or any(count != 1 for count in signatures.values()):
        for row in primary["medications"]:
            for result in row.values():
                result.update(value=None, status="unconfirmed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ocr_json", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--threshold", type=float, default=.90)
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument("--corroborating-ocr", type=Path)
    args = parser.parse_args()
    if not 0 <= args.threshold <= 1 or args.ocr_json.resolve() == args.output.resolve():
        parser.error("Use a threshold in [0, 1] and a separate output file")
    data = json.loads(args.ocr_json.read_text(encoding="utf-8"))
    views = {}
    if args.corroborating_ocr:
        if args.baseline or args.corroborating_ocr.resolve() == args.output.resolve():
            parser.error("Corroboration requires the current extractor and a separate output")
        images = json.loads(args.corroborating_ocr.read_text(encoding="utf-8"))["images"]
        views = {image["image"]: image for image in images}
        if len(views) != len(images) or views.keys() != {image["image"] for image in data["images"]}:
            parser.error("Corroborating OCR must match the original image names exactly")
    result = {**data, "confidence_threshold": args.threshold,
              "images": [legacy_extract(image, args.threshold) if args.baseline
                         else extract_with_second_view(image, views.get(image["image"]), args.threshold)
                         for image in data["images"]]}
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
