"""Extract review-only medication fields from recognize.py JSON."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from fractions import Fraction
import json
import math
from pathlib import Path
import re
from statistics import median
import unicodedata

ALIASES = {
    "name": ("藥品名稱", "藥物名稱", "藥名"),
    "dosage": ("每次劑量", "每次用量", "劑量"),
    "frequency": ("服用頻率", "服用次數", "頻率"),
}
FIELDS = tuple(ALIASES)
LABELS = {label: field for field, aliases in ALIASES.items() for label in aliases}
LABEL_PATTERN = "|".join(sorted(LABELS, key=len, reverse=True))
LABEL = re.compile(rf"^({LABEL_PATTERN})\s*[:：]\s*(.*)$")
CHINESE_DIGITS = dict(zip("一二三四五六七八九", range(1, 10)))
CHINESE_DIGITS["兩"] = 2
CHINESE_NUMBER = r"(?:[一二兩三四五六七八九]?十[一二三四五六七八九]?|[一二兩三四五六七八九])"
NUMBER = rf"(?:[0-9]+(?:\.[0-9]+|\s*/\s*[0-9]+)?|半|{CHINESE_NUMBER})"
UNIT = r"(?:錠|顆|粒|包|滴|噴|膠囊|毫克|毫升|mL|mg|g|μg|mcg|cc|單位)"
AMOUNT = re.compile(rf"({NUMBER})\s*({UNIT})", re.IGNORECASE)
DOSAGE = re.compile(r"(?:每次\s*)?([^()]+?)(?:\s*\(\s*([^()]+?)\s*\))?")
FREQUENCY = re.compile(rf"(?:每日|一天|每天)\s*(?:[1-9][0-9]*|{CHINESE_NUMBER})\s*次")
EMBEDDED_LABEL = re.compile(rf"(?:{LABEL_PATTERN})\s*[:：]")
PLACEHOLDER = re.compile(r"[?？□…]|^(?:[-—–]+|不明|未知|未載明|無|同上|N/A)$", re.IGNORECASE)
USE_LABEL = re.compile(
    r"^(?:用法(?:用量)?|服用方法|使用方法)(?:\s*[:：]\s*(.*)|"
    r"\s*((?:每|一天|【|\[|□|☐|口服|吸入|外用).*))?$"
)
SECTION_END = re.compile(r"^(?:用法|服用方法|使用方法|用途|外觀|警語|注意事項|副作用|總量|藥品總量|規格|藥品規格)(?:$|[\s:：])")
OUT_OF_SCOPE = re.compile(r"非\s*藥\s*物\s*品\s*項|^(?:藥單|用藥清單|處方箋|電子處方箋)$")
FORM_OPTIONS = re.compile(r"[□☐☑☒_＿]|早\s*[、,，]\s*午\s*[、,，]\s*晚")
UNCONFIRMED_USE = re.compile(r"或|不要|不得|不可|不能|可改|若|視情況|二選一")
SCHEDULE = r"(?:每晚睡前|每晚|每早|每天睡前|每日睡前)(?:\s*(?:一次|1\s*次))?"
CLAUSE_END = r"(?=\s*(?:$|[,，、。；;）)]|每次|每天|每日|每早|每晚|一天|使用|服用|吸入))"
USE_FREQUENCY = re.compile(rf"(?:{FREQUENCY.pattern}|{SCHEDULE}){CLAUSE_END}")
USE_DOSE = re.compile(rf"每次\s*({AMOUNT.pattern}){CLAUSE_END}")
INSTRUCTION_BOUNDARY = re.compile(r"^(?:總量|藥品總量|規格|藥品規格|療程|用途|警語|注意事項|副作用)")
INSTRUCTION_TAIL = re.compile(r"([,，、。；;])\s*(?:總量|藥品總量|規格|藥品規格|療程|用途|警語|注意事項|副作用)")

STRENGTH = re.compile(r"(?<![0-9.])[0-9]+(?:\s*\.\s*[0-9]+)?\s*(?:(?:&|＋|\+)\s*(?:[0-9]|$)|(?:mcg|μg|mg|g|mL|毫克|%)\b|%)", re.IGNORECASE)
HAN_NAME = re.compile(r"[\u3400-\u9fff]{3,}")



@dataclass(frozen=True)
class Line:
    index: int
    text: str
    left: float
    right: float
    top: float
    bottom: float
    confidence: float

    @property
    def y(self) -> float:
        return (self.top + self.bottom) / 2

    @property
    def height(self) -> float:
        return self.bottom - self.top


def parse_lines(records: list) -> list[Line]:
    polygons = []
    edge_angles = []
    for index, record in enumerate(records):
        polygon = record["polygon"]
        score = record["confidence"]
        if (len(polygon) != 4 or not all(len(point) == 2 for point in polygon)
                or not all(math.isfinite(value) for point in polygon for value in point)
                or not 0 <= score <= 1):
            raise ValueError(f"Invalid polygon or confidence at OCR line {index}")
        polygons.append(polygon)
        (x0, y0), (x1, y1) = polygon[:2]
        if x1 - x0 > 10:
            angle = math.atan2(y1 - y0, x1 - x0)
            if abs(angle) < math.radians(20):
                edge_angles.append(angle)
    angle = median(edge_angles) if edge_angles else 0.0
    sine, cosine = math.sin(angle), math.cos(angle)
    lines = []
    for index, (record, polygon) in enumerate(zip(records, polygons)):
        xs, ys = zip(*[(x * cosine + y * sine, y * cosine - x * sine) for x, y in polygon])
        if min(xs) == max(xs) or min(ys) == max(ys):
            raise ValueError(f"Degenerate polygon at OCR line {index}")
        lines.append(Line(index, record["text"].strip(), min(xs), max(xs),
                          min(ys), max(ys), record["confidence"]))
    return lines


def rows(lines: list[Line]) -> list[list[Line]]:
    grouped = []
    for line in sorted(lines, key=lambda line: line.y):
        if grouped and abs(line.y - grouped[-1][0].y) <= 0.5 * min(line.height, grouped[-1][0].height):
            grouped[-1].append(line)
        else:
            grouped.append([line])
    return [sorted(row, key=lambda line: line.left) for row in grouped]


def split_label(text: str):
    match = LABEL.fullmatch(text)
    if match:
        return LABELS[match[1]], match[2]
    return LABELS.get(text), ""


def parse_amount(text: str):
    match = AMOUNT.fullmatch(text.strip())
    if not match:
        return None
    number, unit = match.groups()
    if number == "半":
        quantity = Fraction(1, 2)
    elif "十" in number:
        tens, ones = number.split("十")
        quantity = 10 * CHINESE_DIGITS.get(tens, 1) + CHINESE_DIGITS.get(ones, 0)
    elif number in CHINESE_DIGITS:
        quantity = CHINESE_DIGITS[number]
    else:
        try:
            quantity = Fraction(re.sub(r"\s+", "", number))
        except (ValueError, ZeroDivisionError):
            return None
    if quantity <= 0:
        return None
    return quantity, unit.casefold()


def valid_value(field: str, value: str) -> bool:
    text = unicodedata.normalize("NFKC", value).strip()
    if not text or PLACEHOLDER.search(text) or EMBEDDED_LABEL.search(text) or text in LABELS:
        return False
    if field == "dosage":
        match = DOSAGE.fullmatch(text)
        if not match:
            return False
        amount = parse_amount(match[1])
        return amount is not None and (match[2] is None or amount == parse_amount(match[2]))
    if field == "frequency":
        return bool(FREQUENCY.fullmatch(text) or re.fullmatch(SCHEDULE, text))
    return any(char.isalpha() for char in text) and not (
        valid_value("dosage", text) or valid_value("frequency", text) or FORM_OPTIONS.search(text) or SECTION_END.match(text)
    )


def candidate(value: str, *sources: Line) -> dict:
    return {
        "text": value,
        "source_line_indices": [line.index for line in sources],
        "confidence": min(line.confidence for line in sources),
    }


def from_label(row: list[Line]) -> dict:
    candidates = {}
    for position, line in enumerate(row):
        field, text = split_label(line.text)
        if field is None:
            continue
        right = row[position + 1:]
        if (not text and len(right) == 1 and split_label(right[0].text)[0] is None
                and not SECTION_END.match(right[0].text)
                and 0 <= right[0].left - line.right <= 3 * line.height):
            item = candidate(right[0].text, line, right[0])
        else:
            item = candidate(text, line)
        candidates.setdefault(field, []).append(item)
    return candidates


def table_columns(row: list[Line]) -> dict:
    if len(row) != len(FIELDS):
        return {}
    columns = {LABELS.get(line.text): line for line in row}
    if set(columns) != set(FIELDS):
        return {}
    if any(left.right >= right.left for left, right in zip(row, row[1:])):
        return {}
    return columns


def from_table(row: list[Line], columns: dict) -> dict:
    headers = sorted(columns.items(), key=lambda pair: pair[1].left)
    candidates = {}
    for line in row:
        for index, (field, header) in enumerate(headers):
            start = header.left - header.height * 0.6
            end = headers[index + 1][1].left - header.height * 0.6 if index + 1 < len(headers) else math.inf
            if start <= line.left < end:
                if line.right >= end:
                    # A box crossing a column boundary cannot safely be split into values.
                    return {}
                candidates.setdefault(field, []).append(candidate(line.text, header, line))
                break
    return candidates


def summarize(field: str, candidates: list, threshold: float, *, validator=valid_value) -> dict:
    evidence = {}
    for item in candidates:
        key = "".join(unicodedata.normalize("NFKC", item["text"]).split()).casefold()
        if key and (key not in evidence or item["confidence"] > evidence[key]["confidence"]):
            evidence[key] = item
    values = list(evidence.values())
    status, value = "missing", None
    if len(values) > 1:
        status = "ambiguous"
    elif values:
        item = values[0]
        if item["confidence"] < threshold:
            status = "low_confidence"
        elif not validator(field, item["text"]):
            status = "unconfirmed"
        else:
            status, value = "extracted", item["text"]
    elif any(item["confidence"] < threshold for item in candidates):
        status = "low_confidence"
    return {"status": status, "value": value, "candidates": candidates}


def instruction_fields(text: str, *sources: Line) -> dict:
    tail = INSTRUCTION_TAIL.search(text)
    if tail:
        text = text[:tail.start()]
    if INSTRUCTION_BOUNDARY.match(text) or FORM_OPTIONS.search(text) or UNCONFIRMED_USE.search(text):
        return {}
    # Search only a labeled instruction, and only explicit amounts or schedules.
    # Delimiters prevent a range or exponent from becoming a partial amount.
    result = {}
    for field, pattern in (("dosage", USE_DOSE), ("frequency", USE_FREQUENCY)):
        for match in pattern.finditer(text):
            value = match[1] if field == "dosage" else match[0]
            result.setdefault(field, []).append(candidate(value, *sources))
    return result


def use_values(use: Line, lines: list[Line]) -> dict:
    label = USE_LABEL.fullmatch(use.text)
    inline = label[1] or label[2]
    if inline:
        return instruction_fields(inline, use)

    # Read a single horizontal instruction band. Stop at a neighboring label
    # so the total, a warning, or another field cannot become part of this use.
    candidates = sorted(
        (line for line in lines
         if line.left >= use.right
         and abs(line.y - use.y) <= min(line.height, use.height) * 0.60),
        key=lambda line: line.left,
    )
    band = []
    for line in candidates:
        previous = band[-1] if band else use
        max_gap = min(previous.height, line.height) * 1.5 if band else use.height * 8
        if (line.left - previous.right > max_gap or INSTRUCTION_BOUNDARY.match(line.text) or split_label(line.text)[0]
                or USE_LABEL.fullmatch(line.text)):
            break
        band.append(line)
    # Multiple printed alternatives can be scattered across neighboring boxes.
    if any(FORM_OPTIONS.search(line.text) or UNCONFIRMED_USE.search(line.text) for line in band):
        return {}
    result = {}
    for index, line in enumerate(band):
        fields = instruction_fields(line.text, use, line)
        if index + 1 < len(band) and re.search(r"每次\s*$", line.text):
            following = band[index + 1]
            gap = following.left - line.right
            if 0 <= gap <= min(line.height, following.height) * 0.75 and parse_amount(following.text):
                fields.setdefault("dosage", []).append(candidate(following.text, use, line, following))
        for field, items in fields.items():
            result.setdefault(field, []).extend(items)
    return result


def name_value(text: str) -> str:
    text = re.sub(r"^(?:[\[{【]複方[\]}】])?[★*¹²³⁴⁵⁶⁷⁸⁹\s]*", "", text)
    # Ignore adjacent quantity, formulation strength and active-ingredient details.
    text = re.split(r"\s*(?:總量|藥品規格|規格)[：:\s]", text, maxsplit=1)[0]
    strength = STRENGTH.search(text)
    if strength:
        text = text[:strength.start()]
    return text.strip(" ,，;；")


def section_name(anchor: Line, lines: list[Line], use: Line) -> list:
    _, inline = split_label(anchor.text)
    if inline:
        value = name_value(inline)
        return [candidate(value, anchor)] if valid_value("name", value) else []

    # Same-column continuations belong to the first plausible text block to
    # the right. Distant numeric cells and separate row labels do not anchor it.
    height = anchor.height
    boundary = min((line.y for line in lines if anchor.y + height * 0.55 < line.y < use.y
                    and abs(line.left - anchor.left) <= height * 1.5
                    and SECTION_END.match(line.text)), default=use.y - use.height * 0.55)
    options = [
        line for line in lines
        if anchor.y - height * 0.5 <= line.y < boundary
        and height * 0.35 <= line.left - anchor.right <= height * 9
        and split_label(line.text)[0] is None and not SECTION_END.match(line.text)
        and not re.match(r"^(?:藥庫|Medication|Drug Name)\b", line.text, re.I)
        and valid_value("name", name_value(line.text))
        and not re.match(r"^[0-9]|.*[()（）]$", line.text)
    ]
    if not options:
        return []
    earliest = min(line.y for line in options)
    first_band = [line for line in options if line.y - earliest <= height * 0.6]
    first = min(first_band, key=lambda line: line.left)
    if first.y - anchor.y > height * 1.2:
        return []
    aligned = [line for line in options if abs(line.left - first.left) <= height and
               first.y - height * 0.5 <= line.y <= first.y + height * 4]
    chinese = [line for line in aligned if HAN_NAME.fullmatch(name_value(line.text))]
    # A single Chinese display name beneath a strength-bearing Latin display
    # name is a different spelling in this layout. Multiple names stay ambiguous.
    if (len(aligned) == 2 and len(chinese) == 1 and chinese[0] is not first
            and STRENGTH.search(first.text) and re.match(r"[A-Za-z]", name_value(first.text))):
        return [candidate(name_value(chinese[0].text), anchor, chinese[0])]
    return [candidate(name_value(line.text), anchor, line) for line in aligned]


def section_blocks(lines: list[Line]) -> tuple[list, set]:
    names = sorted((line for line in lines if split_label(line.text)[0] == "name"),
                   key=lambda line: line.y)
    table_headers = {line.index for row in rows(lines) if table_columns(row) for line in row}
    names = [line for line in names if line.index not in table_headers]
    uses = [line for line in lines if USE_LABEL.fullmatch(line.text)]
    if not names or not uses:
        return [], set()

    # Side-by-side drug columns require explicit separate labeling. The
    # section fallback purposely abstains instead of crossing a column.
    if any(abs(left.left - right.left) > max(left.height, right.height) * 1.5
           or right.y - left.y < min(left.height, right.height) * 0.75
           for left, right in zip(names, names[1:])):
        return [], {line.index for line in lines}

    blocks, consumed = [], set()
    for index, anchor in enumerate(names):
        limit = names[index + 1].y if index + 1 < len(names) else math.inf
        uses_here = [line for line in uses if anchor.y < line.y < limit
                     and abs(line.left - anchor.left) <= anchor.height * 1.5]
        if not uses_here:
            continue
        consumed.update(line.index for line in lines if anchor.y - anchor.height * 0.55 <= line.y < limit)
        if len(uses_here) != 1:
            continue
        use, = uses_here
        name = section_name(anchor, lines, use)
        if len(name) != 1:
            continue
        block = {"name": name, **use_values(use, lines)}
        # An explicitly labeled field in the same section also counts as
        # evidence. Disagreement with the instruction must stay ambiguous.
        for row in rows([line for line in lines
                         if anchor.y < line.y < limit
                         and abs(line.left - anchor.left) <= anchor.height * 1.5]):
            for field, values in from_label(row).items():
                if field in ("dosage", "frequency"):
                    block.setdefault(field, []).extend(values)
        blocks.append(block)
    return blocks, consumed


def parallel_label_blocks(lines, threshold):
    """Read side-by-side blocks only with a unique, aligned label per field."""
    required = ("name", "dosage", "frequency")
    labeled = {key: [] for key in required}
    for line in lines:
        field, value = split_label(line.text)
        if field in labeled:
            labeled[field].append((line, value))
    names = sorted(labeled["name"], key=lambda item: item[0].left)
    if len(names) < 2 or any(len(labeled[key]) != len(names) for key in required):
        return []
    height = median(line.height for line, _ in names)
    if max(line.y for line, _ in names) - min(line.y for line, _ in names) > height * .6:
        return []
    if any(right.left - left.right < height * 2 for (left, _), (right, _) in zip(names, names[1:])):
        return []
    blocks = []
    for index, (anchor, _) in enumerate(names):
        end = names[index + 1][0].left - height if index + 1 < len(names) else math.inf
        block = {}
        for field in required:
            aligned = [(line, value) for line, value in labeled[field]
                       if abs(line.left - anchor.left) <= height * .65 and line.right < end
                       and line.confidence >= threshold and valid_value(field, value)]
            if len(aligned) != 1:
                return []
            line, value = aligned[0]
            if field != "name" and line.y <= anchor.y + height * .7:
                return []
            block[field] = [candidate(value, line)]
        blocks.append(block)
    return blocks


def extract_image(image: dict, threshold: float, *, allow_parallel=False) -> dict:
    medications = []
    blocks = []
    unmatched = []
    columns = {}
    active_block = None
    previous_table_row = None
    warnings = []
    lines = parse_lines(image["lines"])
    out_of_scope = any(OUT_OF_SCOPE.search(line.text) for line in lines)
    parallel = parallel_label_blocks(lines, threshold) if allow_parallel and not out_of_scope else []
    if parallel:
        sections, consumed = parallel, {line.index for line in lines}
    else:
        sections, consumed = section_blocks(lines) if not out_of_scope else ([], set())
    for row in rows([] if out_of_scope else [line for line in lines if line.index not in consumed]):
        header = table_columns(row)
        if header:
            columns = header
            previous_table_row = row[0]
            active_block = None
            continue
        labeled = from_label(row)
        if labeled:
            columns = {}
            if len(labeled.get("name", [])) > 1:
                unmatched.extend(line.index for line in row)
                warnings.append("multiple_medication_names_in_one_row")
                active_block = None
                continue
            if "name" in labeled or active_block is None:
                active_block = {}
                blocks.append(active_block)
            for field, values in labeled.items():
                active_block.setdefault(field, []).extend(values)
        elif columns:
            if row[0].y - previous_table_row.y > 3.5 * previous_table_row.height:
                columns = {}
                unmatched.extend(line.index for line in row)
                warnings.append("table_row_too_far_from_previous_row")
                continue
            cells = from_table(row, columns)
            # At least one typed cell must anchor the row. Free-form footers do not.
            if any(valid_value(field, item["text"])
                   for field in ("dosage", "frequency") for item in cells.get(field, [])):
                blocks.append(cells)
                previous_table_row = row[0]
            else:
                unmatched.extend(line.index for line in row)
                warnings.append("unconfirmed_table_row")
                columns = {}
        else:
            unmatched.extend(line.index for line in row)
            active_block = None

    if out_of_scope:
        unmatched = [line.index for line in lines]
        warnings.append("non_medication_or_unsupported_document")
    blocks.extend(sections)
    blocks.sort(key=lambda block: min(
        (lines[index].y for values in block.values() for item in values
         for index in item["source_line_indices"]), default=math.inf))
    if not blocks:
        warnings.append("no_confirmable_medication_layout")
    for block in blocks:
        medications.append({field: summarize(field, block.get(field, []), threshold) for field in FIELDS})
    assigned = {index for block in blocks for values in block.values() for item in values
                for index in item["source_line_indices"]}
    return {
        **image,
        **({"parallel_labels": True} if parallel else {}),
        "medications": medications,
        "unassigned_line_indices": sorted(set(unmatched) | (consumed - assigned)),
        "warnings": warnings,
        "requires_review": True,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ocr_json", type=Path)
    parser.add_argument("--threshold", type=float, default=0.90)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 0 <= args.threshold <= 1:
        parser.error("--threshold must be between 0 and 1")
    if args.output.resolve() == args.ocr_json.resolve():
        parser.error("--output must differ from the OCR input")
    data = json.loads(args.ocr_json.read_text(encoding="utf-8"))
    result = {**data, "confidence_threshold": args.threshold,
              "images": [extract_image(image, args.threshold) for image in data["images"]]}
    args.output.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
                           encoding="utf-8")


if __name__ == "__main__":
    main()
