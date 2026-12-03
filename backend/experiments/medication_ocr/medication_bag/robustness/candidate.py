"""Conservative geometric bag rules for offline comparison."""
from collections import defaultdict
import re
from statistics import median
import unicodedata

from backend.experiments.medication_ocr.common.recognize_medication_document import classify, compact
from backend.experiments.medication_ocr.medication_bag.extract_fields import parse_lines, valid_value

KEYS = dict(zip(("藥品名稱", "規格", "每次劑量", "服用頻率", "給藥途徑", "天數", "總量"),
                ("name", "strength", "dosage", "frequency", "route", "duration", "quantity")))
KEYS.update({"藥名":"name", "藥品規格":"strength", "單次劑量":"dosage", "頻率":"frequency",
             "途徑":"route", "療程天數":"duration", "藥品總量":"quantity"})
LABEL = re.compile("^(" + "|".join(sorted(KEYS,key=len,reverse=True)) + r")(?:\s*[:：]?\s*(.*))?$")
TITLE = re.compile(r"(?:用藥)?藥袋(?:[|:]?調劑標籤)?")
OTHER = re.compile(r"處方[箋籤笺線]|(?:用藥|藥品|藥物)清單|^藥單$|(?:醫療|門診)?收據|費用明細")
VALID = {"strength": r"(?:[0-9]+(?:\.[0-9]+)?)\s*(?:mg(?:/mL)?|mcg|g|%)",
         "route": r"口服|外用|吸入|皮下注射", "duration": r"[1-9][0-9]*\s*[天日]",
         "quantity": r"[1-9][0-9]*(?:\.[0-9]+)?\s*(?:錠|顆|粒|mL|包|瓶)"}


def normalized(text):
    return unicodedata.normalize("NFKC", text).strip()


def valid(key, value):
    if key == "name":
        return valid_value(key, value) and bool(re.search(r"[\u3400-\u9fff]{2,}|[a-zA-Z]{3,}", value))
    return bool(re.fullmatch(VALID[key], value, re.I)) if key in VALID else valid_value(key, value)


def geometry(records):
    return [(line.index, normalized(line.text), line.confidence,
             line.left, line.right, line.y, line.height)
            for line in parse_lines(records) if line.text.strip()]


def evaluate(image, cutoff=.90, *, evidence=None):
    lines = image["lines"]
    baseline, _, _ = classify(lines, cutoff)
    boxes = geometry(lines)
    labels = [(box, match) for box in boxes if (match := LABEL.fullmatch(box[1]))]
    names = [box for box, match in labels if KEYS[match[1]] == "name"]
    if not names or baseline in {"medication_list", "prescription", "receipt_detail"}:
        return baseline, []
    top = min(b[5] for b in names)
    header = [b for b in boxes if b[5] < top and b[2] >= .75]
    if any(OTHER.search(compact(b[1])) for b in header):
        return baseline, []
    titles = [b for b in header if b[2] >= cutoff and TITLE.fullmatch(compact(b[1]))]
    anchors = {KEYS[m[1]] for b, m in labels if b[2] >= cutoff}
    if not titles or not {"name", "dosage", "frequency"} <= anchors:
        return baseline, []
    height = median(b[6] for b in names)
    first = min(names, key=lambda b: b[5])
    header_cells = [(b, KEYS[m[1]]) for b, m in labels if abs(b[5]-first[5]) <= .65*height and not m[2]]
    rows = []
    trace = []
    if len({key for _, key in header_cells}) >= 5 and len(names) == 1:
        cells = sorted(header_cells, key=lambda cell: cell[0][3])
        below = sorted((b for b in boxes if b[5] > top + height), key=lambda b: (b[5], b[3]))
        bands = []
        for b in below:
            if not bands or b[5]-bands[-1][0][5] > .62*height:
                bands.append([])
            bands[-1].append(b)
        last = top
        for band in bands:
            if band[0][5]-last > height * 4.6:
                break
            values = defaultdict(list)
            for index, (anchor, key) in enumerate(cells):
                left = anchor[3] - height * .6
                right = cells[index+1][0][3] - height * .6 if index+1 < len(cells) else anchor[3] + 5*height
                values[key] = [(b[1], [anchor[0], b[0]]) for b in band if left <= b[3] < b[4] <= right and b[2] >= cutoff
                               and anchor[2] >= cutoff and valid(key, b[1])]
            if not values["name"] or not (values["dosage"] or values["frequency"]):
                break
            selected = {key:items[0] for key, items in values.items() if len(items)==1}
            rows.append({key:pair[0] for key,pair in selected.items()})
            trace.append({key:pair[1] for key,pair in selected.items()})
            last = band[0][5]
    else:
        # Split parallel sections by name-anchor x, then assign rows by y.
        columns = []
        for name in sorted(names, key=lambda b: b[3]):
            if not columns or name[3]-columns[-1][0][3] > 4*height:
                columns.append([])
            columns[-1].append(name)
        for column_index, column in enumerate(columns):
            column.sort(key=lambda b: b[5])
            left = column[0][3] - height
            right = min(b[3] for b in columns[column_index+1])-height if column_index+1 < len(columns) else float("inf")
            for i, name in enumerate(column):
                if name[2] < cutoff:
                    continue
                end = column[i+1][5]-.65*height if i+1 < len(column) else float("inf")
                values = defaultdict(list)
                for b, match in labels:
                    key = KEYS[match[1]]
                    if b[2]<cutoff or not (left<=b[3]<right and name[5]-.65*height<=b[5]<end):
                        continue
                    value = match[2]
                    source = [b[0]]
                    if not value:
                        nearby = sorted((other for other in boxes if 0<=other[3]-b[4]<=11*height
                                         and other[3]<right and abs(other[5]-b[5])<=.57*height),
                                        key=lambda other: other[3])
                        for other in nearby:
                            if LABEL.fullmatch(other[1]):
                                break
                            if other[2] >= cutoff and valid(key,other[1]):
                                value = other[1]
                                source.append(other[0])
                                break
                            # A weak or unparseable first box can be the actual value.
                            if other[2] >= .45:
                                break
                    if value and not LABEL.fullmatch(value) and valid(key,value):
                        values[key].append((value,source))
                if len(values["name"])==1:
                    selected = {key:items[0] for key,items in values.items() if len(items)==1}
                    rows.append({key:pair[0] for key,pair in selected.items()})
                    trace.append({key:pair[1] for key,pair in selected.items()})
    if evidence is not None:
        evidence.extend(trace)
    return "medication_bag", rows


def evaluate_views(primary, corroborating):
    first, second = evaluate(primary), evaluate(corroborating)
    if first[0] != second[0] and "unknown" not in {first[0], second[0]}:
        return "unknown", []
    if first[0] == "unknown" and second[0] == "medication_bag":
        # Do not let a sharper image override even a weak non-bag heading.
        for box in geometry(primary["lines"]):
            if box[2] >= .75 and OTHER.search(compact(box[1])):
                return first
        return second
    return second if first[0] == second[0] == "medication_bag" and not first[1] else first
