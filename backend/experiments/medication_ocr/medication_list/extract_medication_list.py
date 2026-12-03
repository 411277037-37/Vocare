"""Extract review-only medication rows from OCR of Traditional Chinese medication lists."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
from statistics import median
import unicodedata

from backend.experiments.medication_ocr.medication_bag.extract_fields import Line, candidate, parse_amount, parse_lines, rows, summarize, valid_value

HEADERS = {
    "name": ("藥品名稱", "藥物名稱", "藥名"),
    "strength": ("藥品規格", "藥物規格", "規格", "含量"),
    "dosage": ("每次劑量", "每次用量", "單次劑量", "劑量"),
    "frequency": ("服用頻率", "服用次數", "用藥頻率", "頻率"),
    "quantity": ("藥品總量", "給藥總量", "總數量", "總量"),
}
FIELDS = tuple(HEADERS)
REQUIRED_FIELDS = set(FIELDS) - {"quantity"}
BY_LABEL = {name: field for field, labels in HEADERS.items() for name in labels}
LABELS = "|".join(sorted(BY_LABEL, key=len, reverse=True))
INLINE = re.compile(rf"({LABELS})\s*[:：]\s*")
TITLE = re.compile(r"^(?:用藥清單|藥物清單|藥品清單|藥單)(?:$|[:：])")
STOP = re.compile(r"^(?:備註|注意事項|警語|合計|總計|處方箋|電子處方箋)")
STRENGTH = re.compile(
    r"([0-9]+(?:\.[0-9]+)?)\s*(?:mg|mcg|μg|g|毫克|微克|公克|IU|%)"
    r"(?:\s*/\s*(?:[0-9]+(?:\.[0-9]+)?\s*)?(?:mL|毫升|錠|粒|噴|滴|puff|g))?",
    re.I,
)
PACKAGE = re.compile(r"([1-9][0-9]*)\s*(?:盒|瓶|支|袋)")


def clean(text: str) -> str:
    return unicodedata.normalize("NFKC", text).strip()


def header_for(row: list[Line]) -> dict:
    recognized = [(BY_LABEL.get(clean(line.text).replace(" ", "")), line) for line in row]
    if any(field is None for field, _ in recognized):
        return {}
    result = dict(recognized)
    if len(result) != len(row) or not REQUIRED_FIELDS <= result.keys():
        return {}
    if any(left.right >= right.left for left, right in zip(row, row[1:])):
        return {}
    return result


def value_is_valid(field: str, text: str) -> bool:
    text = clean(text)
    if field == "strength":
        match = STRENGTH.fullmatch(text)
        return bool(match and float(match[1]) > 0)
    if field == "quantity":
        return bool(parse_amount(text) or PACKAGE.fullmatch(text))
    if field == "name":
        return bool(re.search(r"[A-Za-z\u3400-\u9fff]", text) and
                    not (STOP.match(text) or TITLE.match(text) or INLINE.search(text)
                         or STRENGTH.fullmatch(text) or PACKAGE.fullmatch(text)
                         or text in BY_LABEL or text in {"－", "未開立"} or
                         not valid_value("name", text)))
    return valid_value(field, text)


def column_spans(headers: dict) -> list:
    ordered = sorted(headers.items(), key=lambda item: item[1].left)
    starts = [line.left - max(line.height, 12) * 1.15 for _, line in ordered]
    return [(field, line, start, end) for (field, line), start, end in
            zip(ordered, starts, starts[1:] + [math.inf])]


def classify_row(band, spans, height):
    cells: dict[str, list[Line]] = {}
    tagged = {}
    for line in band:
        if line.height > height * 1.75:
            # A tall OCR box can span distinct drug rows. Do not replicate it.
            continue
        matched = [field for field, _, start, end in spans if start <= line.left < end]
        if not matched:
            continue
        field, = matched
        _, _, _, end = next(span for span in spans if span[0] == field)
        text = clean(line.text)
        labels = list(INLINE.finditer(text))
        if len(labels) > 1 and labels[0].start() == 0:
            indices = {key: index for index, (key, *_) in enumerate(spans)}
            fields = [BY_LABEL[label[1]] for label in labels]
            start = indices[field]
            if fields == [span[0] for span in spans[start:start + len(labels)]]:
                for index, label in enumerate(labels):
                    end_pos = labels[index + 1].start() if index + 1 < len(labels) else len(text)
                    value = text[label.end():end_pos].strip(" ;；")
                    tagged.setdefault(fields[index], []).append((value, line))
                continue
        # Unlabeled boxes crossing a column boundary have no safe split.
        if line.right < end:
            cells.setdefault(field, []).append(line)
    return cells, tagged


def group_cells(lines, spans, height):
    name_span = next(span for span in spans if span[0] == "name")
    _, _, start, end = name_span
    names = [line for line in lines if start <= line.left < end and line.right < end
             and line.height <= height * 1.75 and not INLINE.search(line.text)]
    name_indices = {line.index for line in names}

    # Start with non-name cells. A wrapped name can straddle the row center
    # and must not be used to cluster the dose, frequency, or quantity.
    bands = []
    for line in sorted(lines, key=lambda line: line.y):
        if line.index in name_indices or line.height > height * 1.75:
            continue
        if bands and line.y - bands[-1][0].y <= height * 0.65:
            bands[-1].append(line)
        else:
            bands.append([line])
    centers = [median(line.y for line in band) for band in bands]
    ambiguous = set()
    standalone = []
    for name in sorted(names, key=lambda line: line.y):
        nearby = [index for index, center in enumerate(centers)
                  if abs(name.y - center) <= height * 0.70]
        if len(nearby) == 1:
            bands[nearby[0]].append(name)
        elif nearby:
            ambiguous.update(nearby)
        else:
            standalone.append([name])
    ranked = [(centers[i], band) for i, band in enumerate(bands) if i not in ambiguous]
    ranked.extend((band[0].y, band) for band in standalone)
    return [band for _, band in sorted(ranked, key=lambda item: item[0])]


def table_rows(bands, headers, threshold):
    if not bands:
        return []
    spans = column_spans(headers)
    lines = [line for band in bands for line in band]
    height = median(line.height for line in lines)
    output = []
    for band in group_cells(lines, spans, height):
        cells, tagged = classify_row(band, spans, height)
        name_lines = sorted(cells.get("name", []), key=lambda line: (line.y, line.left))
        if not name_lines and "name" not in tagged:
            # Never carry the preceding name into a blank/merged name cell.
            continue
        values = {}
        for field in FIELDS:
            header = headers.get(field)
            candidates = []
            if field == "name" and name_lines:
                name_indices = {line.index for line in name_lines}
                supporting = [line.y for line in band if line.index not in name_indices]
                center = median(supporting) if supporting else None
                wrapped = (
                    len(name_lines) == 2 and center is not None
                    and name_lines[0].y < center < name_lines[1].y
                    and abs(name_lines[0].left - name_lines[1].left) <= height * 0.6
                    and height * 0.65 <= name_lines[1].y - name_lines[0].y <= height * 1.40
                )
                if len(name_lines) == 1 or wrapped:
                    separator = " " if all(line.text.isascii() for line in name_lines) else ""
                    candidates = [candidate(separator.join(line.text for line in name_lines),
                                            header, *name_lines)]
                else:
                    # Multiple plausible names without a clear wrap stay ambiguous.
                    candidates = [candidate(line.text, header, line) for line in name_lines]
            else:
                candidates = [candidate(line.text, header, line) for line in cells.get(field, [])]
            candidates.extend(candidate(value, header, line) for value, line in tagged.get(field, []))
            values[field] = summarize(field, candidates, threshold, validator=value_is_valid)
        name = values["name"]
        if name["value"] is not None:
            output.append(values)
        elif name["status"] in {"low_confidence", "ambiguous"}:
            # There is candidate evidence, but no confirmed identity to which
            # actionable fields can be safely attributed.
            for field in FIELDS[1:]:
                value = values[field]
                if value["value"] is not None:
                    values[field] = {**value, "value": None, "status": "unconfirmed"}
            output.append(values)
    return output


def extract_image(image: dict, threshold: float) -> dict:
    lines = parse_lines(image["lines"])
    result, warnings, headers, bands = [], [], {}, []
    titled = any(TITLE.match(clean(line.text).replace(" ", "")) for line in lines)
    blocked = any(re.match(r"^(?:電子)?處方箋", clean(line.text)) for line in lines)
    if not titled or blocked:
        warnings.append("unconfirmed_medication_list")
    else:
        for band in rows(lines):
            new_header = header_for(band)
            if new_header or any(STOP.match(line.text) for line in band):
                if headers:
                    result.extend(table_rows(bands, headers, threshold))
                headers, bands = new_header, []
            elif headers:
                bands.append(band)
        if headers:
            result.extend(table_rows(bands, headers, threshold))
        if not result:
            warnings.append("no_confirmable_medication_list_rows")
    assigned = {index for row in result for field in row.values() for value in field["candidates"]
                for index in value["source_line_indices"]}
    return {**image, "document_type": "medication_list", "medications": result,
            "unassigned_line_indices": sorted(set(range(len(lines))) - assigned),
            "requires_review": True, "warnings": warnings}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ocr_json", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--threshold", default=0.90, type=float)
    args = parser.parse_args()
    if not 0 <= args.threshold <= 1 or args.output.resolve() == args.ocr_json.resolve():
        parser.error("Use a threshold in [0, 1] and a different output path")
    data = json.loads(args.ocr_json.read_text(encoding="utf-8"))
    result = {**data, "confidence_threshold": args.threshold,
              "images": [extract_image(image, args.threshold) for image in data["images"]]}
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
