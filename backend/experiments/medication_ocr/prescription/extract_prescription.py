"""Classify and extract review-only Traditional Chinese prescriptions."""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import re
from statistics import median

from backend.experiments.medication_ocr.medication_bag.extract_fields import (
    candidate, parse_lines, rows, summarize,
)
from backend.experiments.medication_ocr.medication_list.extract_medication_list import (
    HEADERS as LIST_HEADERS, STRENGTH, clean, group_cells,
    value_is_valid as list_value_is_valid,
)

HEADERS = {
    **{key: LIST_HEADERS[key] for key in ("name", "strength", "dosage", "frequency")},
    "name": (*LIST_HEADERS["name"], "商品名", "藥品名稱及規格", "藥品名稱及規格(劑型劑量)"),
    "dosage": (*LIST_HEADERS["dosage"], "次量", "用量"),
    "frequency": (*LIST_HEADERS["frequency"], "用法"),
    "route": ("給藥途徑", "用藥途徑", "途徑"),
    "duration": ("處方天數", "用藥天數", "給藥天數", "天數", "日數", "給藥日份", "處方日份"),
    "quantity": (*LIST_HEADERS["quantity"], "總量單位"),
}
FIELDS = tuple(HEADERS)
BY_LABEL = {label: field for field, labels in HEADERS.items() for label in labels}
LAYOUT_LABELS = {**BY_LABEL, "學名": "generic", "用量及用法": "regimen", "健保碼": "metadata",
                 "備註": "notes", "項": "item", "名": "generic"}
TOKEN = "|".join(sorted(BY_LABEL, key=len, reverse=True))
TAG = re.compile(rf"({TOKEN})\s*:\s*")
RX_TITLE = re.compile(r"(?:(?:門診|電子|慢性病連續|慢性病)?處方[箋籤笺])")
FACILITY_TITLE = re.compile(r"[\u3400-\u9fff]{1,20}(?:醫院|診所)(?:門診|連續|慢性病連續)?處方[箋籤笺]")
NHI_TITLE = re.compile(r"全民健康保險門診交付[調詢]劑處方[箋籤笺線]")
GLOBAL_DAYS = re.compile(r"給藥日份:\s*(0*[1-9][0-9]{0,2})\s*(?:天|日)")
ABBREVIATION = re.compile(r"QD|BID|TID|QID|QN|HS|QHS|QOD|PRN", re.I)
DECIMAL = r"(?:[0-9]+(?:\.[0-9]+)?)"
COUNT_UNIT = r"(?:TAB|CAP|UNIT|PEN|TUBE|mL|CC|錠|顆|粒|包|滴|噴|盒|瓶|支)"
UNIT_VALUE = re.compile(rf"({DECIMAL})\s*({COUNT_UNIT})", re.I)
COUNT_ONLY = re.compile(DECIMAL)
REGIMEN = re.compile(rf"({DECIMAL})\s*({COUNT_UNIT})?\s+([A-Za-z]+)\s*[*×]\s*([0-9]{{1,3}})(?:\s*(天|日))?", re.I)
DRUG_CODE = re.compile(r"(?:[0-9]+\s*)?[A-Z]{2}[0-9]{7,12}",re.I)
ANNOTATION = re.compile(r"\s*[【\[][^】\]]{1,12}[】\]]$")
IU_STRENGTH = re.compile(r"[0-9]+(?:\.[0-9]+)?\s*IU(?:/[0-9]+(?:\.[0-9]+)?\s*mL)?(?:/pen)?", re.I)
COMPOUND = re.compile(r"[0-9]+(?:\.[0-9]+)?\s*mg\s*\+\s*[0-9]+(?:\.[0-9]+)?\s*mg(?:/tab)?",re.I)

RECEIPT = re.compile(r"收據|門診費用明細")
BAG_TITLE = re.compile(r"(?:合成|用藥|示範)?藥袋")
LIST_TITLE = re.compile(r"(?:用藥|藥物|藥品)清單|藥單")
STOP = re.compile(r"^(?:備註|警語|注意事項|副作用|適應症|合計|總計|費用|核章)")
ROUTE = re.compile(r"口服|內服|外用|吸入|鼻用|舌下|眼用|耳用|皮下|肌肉注射|靜脈注射|PO|IV|IM|SC", re.I)
DAYS = re.compile(r"[1-9][0-9]{0,2}(?:\s*(?:天|日))?")
INTERVAL = re.compile(r"每\s*(?:[1-9][0-9]*|[一二兩三四五六七八九十]+)\s*小時\s*(?:一次|1\s*次)")
AS_NEEDED = re.compile(r"需要時(?:使用|服用)?|必要時(?:使用|服用)?|PRN", re.I)


def value_is_valid(field: str, text: str, *, numeric_dose=False, numeric_days=False,
                   numeric_quantity=False) -> bool:
    text = clean(text)
    if field == "route":
        return bool(ROUTE.fullmatch(text))
    if field == "duration":
        return bool(DAYS.fullmatch(text) and (numeric_days or text.endswith(("天", "日"))))
    if field == "strength" and (IU_STRENGTH.fullmatch(text) or COMPOUND.fullmatch(text)):
        return True
    if field in ("dosage", "quantity"):
        match = UNIT_VALUE.fullmatch(text)
        if match and float(match[1]) > 0:
            return True
        if ((field == "quantity" and numeric_quantity) or (field == "dosage" and numeric_dose)) and COUNT_ONLY.fullmatch(text) and float(text) > 0:
            return True
    if field == "frequency" and (INTERVAL.fullmatch(text) or AS_NEEDED.fullmatch(text) or ABBREVIATION.fullmatch(text)):
        return True
    if field == "name" and (TAG.search(text) or RX_TITLE.fullmatch(text)
                            or RECEIPT.search(text) or STOP.search(text)):
        return False
    return list_value_is_valid(field, text)


def header_for(band):
    headers = {}
    preceding = None
    for line in band:
        text = "".join(clean(line.text).split())
        field = LAYOUT_LABELS.get(text)
        if text == "單位" and preceding in {"dosage", "quantity"}:
            field = preceding + "_unit"
        if field:
            if field in headers:
                return {}
            headers[field] = line
        preceding = field
    if "name" not in headers or len(headers) < 3 or not ({"dosage", "frequency", "regimen"} & headers.keys()):
        return {}
    ordered = sorted(headers.values(), key=lambda line: line.left)
    if any(a.right >= b.left for a, b in zip(ordered, ordered[1:])):
        return {}
    return headers


def classify(bands, threshold):
    """Require a recognized title and corroborating table, with a negative veto."""
    title_lines, headers = [], {}
    for header_index, band in enumerate(bands):
        headers = header_for(band)
        if headers:
            break
        title_lines.extend(band)
    solid = {field for field, line in headers.items() if line.confidence >= threshold}
    negatives = defaultdict(list)
    accepted = []
    for line in title_lines:
        text = "".join(clean(line.text).split()).strip("[]【】:")
        if line.confidence >= min(threshold, 0.75):
            if RECEIPT.search(text):
                negatives["receipt_detail"].append(line.index)
            elif BAG_TITLE.fullmatch(text):
                negatives["medication_bag"].append(line.index)
            elif LIST_TITLE.fullmatch(text):
                negatives["medication_list"].append(line.index)
        if "name" not in solid or len(solid) < 3:
            continue
        # A complete prescription-specific table can corroborate the title.
        # Require both route and duration, which ordinary medication lists lack.
        corroborated = (
            {"dosage", "frequency", "route", "duration", "quantity"} <= solid
            and line.confidence >= min(threshold, 0.75)
            and (RX_TITLE.fullmatch(text) or FACILITY_TITLE.fullmatch(text))
            and has_prescription_row(bands[header_index + 1:], headers, threshold)
        )
        if corroborated:
            accepted.append(line.index)
        elif RX_TITLE.fullmatch(text) and (
            line.confidence >= threshold or (line.confidence >= 0.85 and {"route", "duration"} <= solid)
        ):
            accepted.append(line.index)
        elif FACILITY_TITLE.fullmatch(text) and line.confidence >= threshold and (
            {"dosage", "frequency"} <= solid and bool({"duration", "route"} & solid)
        ):
            accepted.append(line.index)
        elif NHI_TITLE.fullmatch(text) and line.confidence >= 0.85 and {"regimen", "quantity"} <= solid:
            if any(other.confidence >= threshold and GLOBAL_DAYS.fullmatch(clean(other.text))
                   for other in title_lines):
                accepted.append(line.index)
    if accepted and not negatives:
        return "prescription", sorted(accepted + [headers[key].index for key in solid])
    if accepted or len(negatives) != 1:
        return "unknown", sorted(accepted + [i for values in negatives.values() for i in values])
    kind, = negatives
    return kind, negatives[kind]


def has_prescription_row(bands, headers, threshold):
    body = []
    for band in bands:
        if header_for(band) or any(STOP.match(clean(line.text)) for line in band):
            break
        body.append(band)
    return any(all(row[field]["value"] is not None
                   for field in ("name", "dosage", "frequency", "route", "duration"))
               for row in table_rows(body, headers, threshold))


def column_spans(headers):
    ordered = sorted(headers.items(), key=lambda item: item[1].left)
    # Centered headers sit above cells with left- and right-aligned text.
    starts = [-math.inf if ordered[0][0] == "generic" else ordered[0][1].left - ordered[0][1].height * 1.2]
    starts.extend((left.right + right.left) / 2 for (_, left), (_, right) in zip(ordered, ordered[1:]))
    return [(field, line, begin, end) for (field, line), begin, end
            in zip(ordered, starts, starts[1:] + [math.inf])]


def tagged_values(text, spans, position):
    """Recover labels in a merged box only when they follow adjacent header order."""
    tags = list(TAG.finditer(text))
    keys = [BY_LABEL[tag[1]] for tag in tags]
    if not tags or tags[0].start() or keys != [s[0] for s in spans[position:position + len(keys)]]:
        return []
    return [(key, text[tag.end():tags[i+1].start() if i+1 < len(tags) else len(text)].strip(" ;"))
            for i, (key, tag) in enumerate(zip(keys, tags))]


def add_compound_columns(found, global_days):
    for field in ("dosage", "quantity"):
        unit_field = field + "_unit"
        if unit_field not in found:
            continue
        numbers, units = found[field], found[unit_field]
        if len(numbers) == len(units) == 1 and COUNT_ONLY.fullmatch(clean(numbers[0]["text"])):
            num, unit = numbers[0], units[0]
            if re.fullmatch(COUNT_UNIT, clean(unit["text"]), re.I):
                found[field] = [{
                    "text": f'{num["text"]} {unit["text"]}',
                    "source_line_indices": list(dict.fromkeys(num["source_line_indices"] + unit["source_line_indices"])),
                    "confidence": min(num["confidence"], unit["confidence"]),
                }]
    for item in found["generic"]:
        text = clean(item["text"])
        joined = re.search(r"([0-9]+(?:\.[0-9]+)?\s*mg)\s*\+\s*[A-Za-z ]+"
                           r"([0-9]+(?:\.[0-9]+)?\s*mg(?:/tab)?)$", text, re.I)
        if joined:
            found["strength"].append({**item, "text": "+".join(joined.groups())})
            continue
        strength = re.search(r"[0-9]+(?:\.[0-9]+)?\s*mg(?=/F\.C\.\s*Tab$)", text, re.I)
        if strength:
            found["strength"].append({**item, "text": strength[0]})
    for item in found["regimen"]:
        match = REGIMEN.fullmatch(clean(item["text"]))
        if not match:
            continue
        amount, unit, frequency, days, day_unit = match.groups()
        found["dosage"].append({**item, "text": f"{amount} {unit}" if unit else amount})
        found["frequency"].append({**item, "text": frequency})
        if day_unit:
            found["duration"].append({**item, "text": f"{days}{day_unit}"})
        elif global_days and int(days) == global_days[0]:
            evidence = global_days[1]
            found["duration"].append({
                "text": days, "source_line_indices": [*item["source_line_indices"], evidence.index],
                "confidence": min(item["confidence"], evidence.confidence),
            })


def row_candidates(band, spans, height, global_days=None):
    found = defaultdict(list)
    name_lines = []
    for line in band:
        # Tall detections may contain vertically merged values from multiple rows.
        if line.height > height * 1.75:
            continue
        for position, (field, header, start, end) in enumerate(spans):
            if not start <= line.left < end:
                continue
            text = clean(line.text)
            # A right-aligned token can start just before its centered header's
            # geometric boundary. Only an explicit single token and the next
            # compatible column may resolve that small overhang.
            if position + 1 < len(spans) and end - line.left <= height * 0.7:
                next_field, next_header, _, next_end = spans[position + 1]
                if line.right <= next_end and (
                    (next_field == field + "_unit" and re.fullmatch(COUNT_UNIT, text, re.I))
                    or (field == "dosage_unit" and next_field == "frequency" and ABBREVIATION.fullmatch(text))
                ):
                    found[next_field].append(candidate(line.text, next_header, line))
                    break
            tagged = tagged_values(text, spans, position)
            if tagged:
                for offset, (key, value) in enumerate(tagged):
                    found[key].append(candidate(value, spans[position + offset][1], line))
            elif (field in {"dosage", "quantity"} and position + 1 < len(spans)
                  and spans[position + 1][0] == field + "_unit"
                  and line.right < spans[position + 1][3]
                  and UNIT_VALUE.fullmatch(clean(line.text))):
                found[field].append(candidate(line.text, header, spans[position + 1][1], line))
            elif (line.right <= end + height * 0.18 or
                  (field == "duration" and DAYS.fullmatch(text) and line.right <= end + height * 0.45)):
                if field == "name":
                    if not DRUG_CODE.fullmatch(clean(line.text)):
                        name_lines.append(line)
                else:
                    found[field].append(candidate(line.text, header, line))
            break
    add_compound_columns(found, global_days)
    if not name_lines:
        return found
    name_lines.sort(key=lambda line: (line.y, line.left))
    header = next(span[1] for span in spans if span[0] == "name")
    supporting = [line.y for line in band if line not in name_lines]
    center = median(supporting) if supporting else None
    wrapped = (
        len(name_lines) == 2 and center is not None
        and name_lines[0].y < center < name_lines[1].y
        and abs(name_lines[0].left - name_lines[1].left) <= height * 0.6
        and height * 0.65 <= name_lines[1].y - name_lines[0].y <= height * 1.40
    )
    if len(name_lines) > 1 and not wrapped:
        found["name"].extend(candidate(line.text, header, line) for line in name_lines)
        return found
    separator = " " if all(line.text.isascii() for line in name_lines) else ""
    text = separator.join(line.text for line in name_lines)
    # A clearly unit-bearing suffix can be recorded separately from the name.
    normalized = ANNOTATION.sub("", clean(text)).strip()
    if normalized.startswith("(") and normalized.endswith(")") and normalized.count("(") == 1:
        normalized = normalized[1:-1].strip()
    name, space, suffix = normalized.rpartition(" ")
    if not (space and name and STRENGTH.fullmatch(suffix)):
        # The strength itself can include spaces (e.g. "5 mg").
        for match in STRENGTH.finditer(normalized):
            if match.start() > 0 and normalized[match.start()-1].isspace() and match.end() == len(normalized):
                name, suffix = normalized[:match.start()].rstrip(), match[0]
                break
        else:
            name, suffix = normalized, None
    found["name"].append(candidate(name, header, *name_lines))
    if suffix is not None:
        found["strength"].append(candidate(suffix, header, *name_lines))
    return found


def table_rows(bands, headers, threshold, global_days=None):
    lines = [line for band in bands for line in band]
    if not lines:
        return []
    height = median(line.height for line in lines)
    spans = column_spans(headers)
    out = []
    for band in group_cells(lines, spans, height):
        candidates = row_candidates(band, spans, height, global_days)
        if not candidates["name"]:
            continue
        def validate(field, value):
            return value_is_valid(
                field, value, numeric_dose="regimen" in headers,
                numeric_days="regimen" in headers or {"generic", "dosage_unit"} <= headers.keys(),
                numeric_quantity="quantity" in headers and clean(headers["quantity"].text) == "總數量",
            )

        result = {field: summarize(field, candidates[field], threshold, validator=validate)
                  for field in FIELDS}
        name = result["name"]
        if name["status"] in {"missing", "unconfirmed"}:
            continue
        if name["value"] is None:
            # Keep review evidence, but do not attach other values to an uncertain drug.
            for field in FIELDS[1:]:
                if result[field]["value"] is not None:
                    result[field].update(value=None, status="unconfirmed")
        out.append(result)
    return out


def extract_image(image: dict, threshold: float = 0.90) -> dict:
    bands = rows(parse_lines(image["lines"]))
    kind, evidence = classify(bands, threshold)
    warnings, extracted, headers, body = [], [], {}, []
    if kind == "prescription":
        global_refs = []
        for band in bands:
            if header_for(band):
                break
            for line in band:
                match = GLOBAL_DAYS.fullmatch(clean(line.text))
                if match and line.confidence >= threshold:
                    global_refs.append((int(match[1]), line))
        global_days = global_refs[0] if global_refs and len({x[0] for x in global_refs}) == 1 else None
        for band in bands:
            new = header_for(band)
            if new or any(STOP.match(clean(line.text)) for line in band):
                if headers:
                    extracted.extend(table_rows(body, headers, threshold, global_days))
                headers, body = new, []
            elif headers:
                body.append(band)
        if headers:
            extracted.extend(table_rows(body, headers, threshold, global_days))
        if not extracted:
            warnings.append("no_confirmable_prescription_rows")
    else:
        warnings.append("prescription_not_confirmed")
    assigned = set(evidence) | {
        index for row in extracted for result in row.values()
        for item in result["candidates"] for index in item["source_line_indices"]
    }
    return {**image, "document_type": kind, "classification_source_line_indices": evidence,
            "medications": extracted, "requires_review": True, "warnings": warnings,
            "unassigned_line_indices": sorted(set(range(len(image["lines"]))) - assigned)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ocr_json", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--threshold", type=float, default=0.90)
    args = parser.parse_args()
    if not 0 <= args.threshold <= 1 or args.output.resolve() == args.ocr_json.resolve():
        parser.error("Use a threshold in [0, 1] and a different output file")
    data = json.loads(args.ocr_json.read_text(encoding="utf-8"))
    result = {**data, "confidence_threshold": args.threshold,
              "images": [extract_image(image, args.threshold) for image in data["images"]]}
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
