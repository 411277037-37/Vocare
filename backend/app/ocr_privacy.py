"""Personal-data masking for PaddleOCR document drafts, applied before anything is stored or returned.

The OCR worker returns every recognized line with its text and polygon. Medication bags and prescriptions also
print the patient's name, ID number, phone, address, chart number and the prescriber. This module uses both the
text and the line geometry to find those values and masks them in the draft itself, so the review draft row, the
OCR history, the prescription audit rows and the API response only ever see masked text.

Medication and pickup data are protected: a line that is the source of a medication or pickup field candidate
is never blanked as a whole, and text that a field candidate was read from is never masked there.

Long-term stores keep a content-free audit (``minimal_field`` / ``audit_summary``): field candidates, their
confidence and source line indices, but no OCR text and no coordinates.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import re
from typing import Any

REDACTED_LINE = "〔個資已遮蔽〕"
NAME_MASK = "〔姓名〕"
PII_MASK = "〔個資〕"

# --- labels ---------------------------------------------------------------------------------------------------
# Each character lists the characters OCR commonly confuses it with (simplified forms, look-alikes), so a
# mis-read label such as 「姓召」, 「身分証號」, 「電詁」 or 「地扯」 is still recognized.
_CONFUSABLE = {
    "姓": "姓娃妵性", "名": "名召各吕呂", "身": "身射", "分": "分份", "證": "證証澄", "號": "號号虎",
    "電": "電电雷", "話": "話话詁活括", "手": "手", "機": "機机", "地": "地", "址": "址扯趾阯", "住": "住往",
    "病": "病", "歷": "歷历歴曆例", "出": "出", "生": "生", "日": "日曰", "健": "健建", "保": "保", "卡": "卡",
    "醫": "醫医", "師": "師师帥", "藥": "藥药", "性": "性", "別": "別别", "年": "年", "齡": "齡龄", "聯": "聯联",
    "絡": "絡络", "患": "患", "者": "者", "人": "人入", "統": "統统", "編": "編编", "會": "會会", "員": "員员",
    "帳": "帳帐", "就": "就", "序": "序", "調": "調调", "劑": "劑剂", "籍": "籍", "戶": "戶户", "居": "居",
    "緊": "緊紧", "急": "急", "屬": "屬属", "家": "家", "代": "代", "碼": "碼码",
}
_LABELS = (
    "姓名", "病患", "病人", "患者", "身分證", "身份證", "身分證號", "證號", "統一編號", "統編", "出生", "生日",
    "年齡", "性別", "電話", "手機", "聯絡", "地址", "住址", "居住地", "戶籍", "病歷", "病歷號", "健保卡", "卡號",
    "醫師", "藥師", "調劑者", "調劑人", "醫院代號", "機構代號", "就醫序號", "會員", "帳號", "家屬", "緊急聯絡",
    "領藥人", "代領人", "簽名", "簽收", "收件人", "聯絡人", "監護人",
)
_ENGLISH_LABELS = r"\b(?:patient|dob|date\s+of\s+birth|birth|phone|tel|mobile|address|mrn|chart\s*no|id\s*no)\b|\bname\s*[:：]"


def _label_pattern(label):
    return r"\s*".join(f"[{re.escape(_CONFUSABLE.get(char, char))}]" for char in label)


def _label_variants(label):
    yield _label_pattern(label)
    if len(label) >= 3:  # one unreadable inner character of a longer label, e.g. 「身?證號」
        for skip in range(1, len(label) - 1):
            parts = [_label_pattern(char) if index != skip else r"[^\s\d:：]" for index, char in enumerate(label)]
            yield r"\s*".join(parts)


_LABEL_ALTERNATION = "|".join(sorted({variant for label in _LABELS for variant in _label_variants(label)},
                                     key=len, reverse=True))
_LABEL = re.compile(rf"(?:{_LABEL_ALTERNATION})|{_ENGLISH_LABELS}", re.IGNORECASE)
_SEPARATORS = " \t:：;；,，.。、-－_()（）[]【】|"

# --- identifiers ----------------------------------------------------------------------------------------------
_EDGE_L, _EDGE_R = r"(?<![A-Za-z0-9])", r"(?![A-Za-z0-9])"
_ID = re.compile(rf"{_EDGE_L}[A-Za-z][\s-]?[1289](?:[\s-]?\d){{8}}{_EDGE_R}")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_MOBILE = re.compile(rf"{_EDGE_L}(?:\+?886[-\s]?|0)9\d{{2}}[-\s]?\d{{3}}[-\s]?\d{{3}}{_EDGE_R}")
_LANDLINE = re.compile(rf"{_EDGE_L}(?:\(0\d{{1,2}}\)\s?\d{{3,4}}[-\s]?\d{{4}}|0\d{{1,2}}[-\s]\d{{3,4}}[-\s]?\d{{4}})"
                       rf"{_EDGE_R}")
_LONG_NUMBER = re.compile(rf"{_EDGE_L}\d{{6,}}{_EDGE_R}")
_DIGITISH_TOKEN = re.compile(r"[A-Za-z0-9|]{9,12}")
_OCR_DIGITS = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "|": "1"})
_ADDRESS = re.compile(r"\d+\s*[號号](?!碼)")
_ADDRESS_PARTS = re.compile(r"[路街道巷弄段]")
_ADDRESS_AREA = re.compile(r"[市縣县區区鄉乡鎮镇里村]")
_MASK_TOKEN = re.compile(r"〔[^〕]*〕")
_HONORIFIC = re.compile(r"([一-鿿]{1,3})(?:先生|女士|小姐)")

# --- unlabeled names ------------------------------------------------------------------------------------------
_SURNAMES = set(
    "陳林黃張李王吳劉蔡楊許鄭謝洪郭邱曾廖賴徐周葉蘇莊呂江何蕭羅高潘簡朱鍾游彭詹胡施沈余盧梁趙顏柯翁魏孫戴范"
    "方宋鄧杜傅侯曹薛丁卓阮馬董溫唐藍蔣石古紀姚連馮歐程湯田康姜白汪鄒尤巫鐘黎涂龔嚴韓袁金童陸夏柳凃邵錢伍倪"
    "于譚駱熊任甘秦顧毛章史官萬俞雷粘饒闕凌崔尹孔辛武辜陶段龍韋葛池孟褚殷麥賀賈莫文管關向包丘梅華利裴樊房全"
    "佘左花")
_COMPOUND_SURNAMES = ("歐陽", "張簡", "范姜", "司馬", "諸葛", "上官", "東方", "張廖", "周黃", "陳李")
# Characters that place a short line in the medication or document vocabulary rather than among personal names.
_NOT_NAME = set(
    "錠膠囊粒包克毫升次日天餐前後服用藥片水液膏劑散丸每早午晚睡飯口外量期號院所局科診處方箋袋單細範示說顆支"
    "痛熱咳血壓糖胃腸炎症病效適禁忌注意副作存冷藏避孕婦兒童時分鐘公素黴酸鹽鈉鉀鈣鐵鋅維錠妥疼匹靈脂醇"
    "胺酯眠鎮止瀉便秘喘鼻敏膚眼耳喉肝腎腦骨關節週年份計共總額費元張頁第類型狀態領證碼")


def _box(line):
    xs = [point[0] for point in line["polygon"]]
    ys = [point[1] for point in line["polygon"]]
    left, right, top, bottom = min(xs), max(xs), min(ys), max(ys)
    return {"left": left, "right": right, "top": top, "bottom": bottom,
            "height": max(bottom - top, 1.0), "y": (top + bottom) / 2}


def _strip(text):
    return text.strip(_SEPARATORS)


def _looks_like_name(token):
    token = token.strip()
    for suffix in ("先生", "女士", "小姐"):
        if token.endswith(suffix) and len(token) > len(suffix) + 1:
            token = token[: -len(suffix)]
    if not re.fullmatch(r"[一-鿿]{2,4}", token):
        return False
    compound = token[:2] in _COMPOUND_SURNAMES
    if not compound and (token[0] not in _SURNAMES or len(token) == 4):
        return False
    rest = token[2:] if compound else token[1:]
    return bool(rest) and not any(char in _NOT_NAME for char in rest)


def _honorific(match):
    name = match.group(1)
    return NAME_MASK if name[0] in _SURNAMES or name[:2] in _COMPOUND_SURNAMES else match.group(0)


def _normalized_digits(token):
    return token[0] + token[1:].translate(_OCR_DIGITS)


def mask_identifiers(text, *, long_numbers=True):
    """Mask ID numbers, phone numbers, e-mail addresses and (optionally) long digit runs inside one line."""
    def ocr_tolerant(match):
        token = match.group(0)
        if sum(char.isdigit() for char in token) < 6:
            return token
        fixed = _normalized_digits(token)
        if _ID.fullmatch(fixed):
            return "〔證號〕"
        if _MOBILE.fullmatch(fixed):
            return "〔電話〕"
        return token

    text = _ID.sub("〔證號〕", text)
    text = _EMAIL.sub("〔電子郵件〕", text)
    text = _MOBILE.sub("〔電話〕", text)
    text = _LANDLINE.sub("〔電話〕", text)
    text = _DIGITISH_TOKEN.sub(ocr_tolerant, text)
    if long_numbers:
        text = _LONG_NUMBER.sub("〔數字〕", text)
    return text


def _is_address(text):
    return bool(_ADDRESS.search(text) and _ADDRESS_PARTS.search(text) and _ADDRESS_AREA.search(text))


def _label_role(text):
    """``(kind, value)``: 'key' when the line is only a label, 'pair' when a label starts or keys the line."""
    text = _MASK_TOKEN.sub(lambda token: " " * len(token.group(0)), text)
    match = _LABEL.search(text)
    if match is None:
        return None, None
    before, after = _strip(text[: match.start()]), text[match.end():]
    labelled_after = after[:1] in (":", "：") or not before
    if not _strip(after) and len(before) <= 4:
        return "key", None
    if labelled_after:
        value = _strip(re.sub(r"^[\s:：]+", "", after))
        # 「姓名：王小明 性別：男」: the value stops at the next label.
        following = _LABEL.search(value)
        value = _strip(value[: following.start()]) if following else value
        return "pair", value
    return None, None


def _neighbor(lines, boxes, index, *, page_height):
    """The value cell of a label: the nearest line to its right on the same row, else the line just below."""
    box = boxes[index]
    right = [(boxes[i]["left"] - box["right"], i) for i in range(len(lines)) if i != index
             and abs(boxes[i]["y"] - box["y"]) <= .55 * min(box["height"], boxes[i]["height"])
             and boxes[i]["left"] >= box["right"] - .3 * box["height"]
             and boxes[i]["left"] - box["right"] <= 8 * box["height"]]
    if right:
        return min(right)[1]
    below = [(boxes[i]["top"] - box["bottom"], i) for i in range(len(lines)) if i != index
             and 0 <= boxes[i]["top"] - box["bottom"] <= min(1.6 * box["height"], .1 * page_height)
             and abs(boxes[i]["left"] - box["left"]) <= 2.5 * box["height"]]
    return min(below)[1] if below else None


def _alone(boxes, index):
    box = boxes[index]
    return not any(i != index and abs(other["y"] - box["y"]) <= .55 * min(box["height"], other["height"])
                   for i, other in enumerate(boxes))


def _evidence_lists(draft):
    """Every evidence object in the draft, so a masked line reads the same everywhere it is quoted."""
    yield from draft.get("ocr_lines") or []
    yield from draft.get("corroborating_ocr_lines") or []
    yield from (draft.get("classification") or {}).get("sources") or []
    for fields in _field_maps(draft):
        for field in fields.values():
            for option in field.get("candidates", []):
                yield from option.get("sources", [])


def _field_maps(draft):
    for row in draft.get("medications") or []:
        yield row["fields"]
    if draft.get("prescription"):
        yield draft["prescription"]


def _protected(draft):
    """Lines that medication or pickup field candidates were read from, with the text read from each."""
    protected: dict[tuple[str, int], set[str]] = {}
    for fields in _field_maps(draft):
        for field in fields.values():
            values = {str(value) for value in (field.get("candidate_value"),) if value not in (None, "")}
            for option in field.get("candidates", []):
                texts = {str(option[key]) for key in ("value", "ocr_value") if option.get(key) not in (None, "")}
                for source in option.get("sources", []):
                    protected.setdefault((source["view"], source["source_line_index"]), set()).update(values | texts)
    return protected


def _redact_view(lines, view, protected, medication_lines, stats):
    """Masked text for each line of one OCR view, plus personal values found next to labels."""
    if not lines:
        return {}, set()
    boxes = [_box(line) for line in lines]
    page_height = max(box["bottom"] for box in boxes) - min(box["top"] for box in boxes) or 1.0
    guarded = {index for (kind, index) in protected if kind == view}
    # Names sit in the document header: above the first line that feeds a field (or the top third).
    third = min(box["top"] for box in boxes) + page_height / 3
    rows = [boxes[i]["top"] for (kind, i) in medication_lines if kind == view and i < len(boxes)]
    header_limit = max(third, min(rows)) if rows else third
    texts = [line["raw_text"] for line in lines]
    redacted: dict[int, str] = {}
    values: set[str] = set()
    for index, text in enumerate(texts):
        kind, value = _label_role(text)
        if kind is None:
            continue
        if index in guarded:
            if kind == "pair" and value and not any(value in kept or kept in value for kept in protected[(view, index)]):
                values.add(value)
            continue
        redacted[index] = REDACTED_LINE
        stats["labelled_line"] += 1
        if kind == "pair" and value:
            values.add(value)
        partner = _neighbor(lines, boxes, index, page_height=page_height) if kind == "key" or not value else None
        if partner is not None and partner not in guarded and _label_role(texts[partner])[0] is None:
            redacted[partner] = REDACTED_LINE
            values.add(_strip(texts[partner]))
            stats["label_value"] += 1
    for index, text in enumerate(texts):
        if index in redacted:
            continue
        if index in guarded:
            kept = protected[(view, index)]
            masked = mask_identifiers(text, long_numbers=False)
            # 「王小明 普拿疼 500mg」: a name-like token that no field candidate was read from.
            tokens = [token for token in re.split(r"\s+", masked) if token]
            for token in tokens:
                if _looks_like_name(token) and not any(token in item or item in token for item in kept):
                    masked = masked.replace(token, NAME_MASK)
                    stats["unlabelled_name"] += 1
        elif _is_address(text):
            redacted[index] = REDACTED_LINE
            stats["address"] += 1
            continue
        elif _looks_like_name(_strip(text)) and (boxes[index]["top"] < header_limit or _alone(boxes, index)):
            # A name-shaped line in the header, or on a row of its own elsewhere (signatures, recipients);
            # a drug name inside a table has its dosage and quantity cells beside it.
            redacted[index] = REDACTED_LINE
            stats["unlabelled_name"] += 1
            continue
        else:
            masked = _HONORIFIC.sub(_honorific, mask_identifiers(text))
        if masked != text:
            stats["identifier"] += 1
            redacted[index] = masked
    return redacted, values


def _spreadable(value, protected_texts):
    """Only identifier-shaped values are masked elsewhere, never text a medication or pickup field uses."""
    value = value.strip()
    if len(value) < 2 or any(value in text or text in value for text in protected_texts if len(text) >= 2):
        return False
    name = re.fullmatch(r"[\u4e00-\u9fff]{2,4}(?:先生|女士|小姐)?", value)
    if name and not any(char in _NOT_NAME for char in value[1:4]):
        return True
    return sum(char.isdigit() for char in value) >= 4 or _is_address(value)


def _mask_values(text, values, keep=()):
    for value in sorted(values, key=len, reverse=True):
        if value in text and not any(value in item for item in keep):
            text = text.replace(value, PII_MASK)
    return text


def redact_draft(draft):
    """Return ``(masked_draft, stats)`` for a MedicationDocumentDraft (model or dict); the input is not changed.

    A dict needs only the standard library, so the OCR acceptance tools can mask drafts in the OCR environment.
    """
    data = deepcopy(draft.model_dump(mode="json") if hasattr(draft, "model_dump") else draft)
    stats: Counter[str] = Counter()
    protected = _protected(data)
    medication_lines = {(source["view"], source["source_line_index"]) for row in data.get("medications") or []
                        for field in row["fields"].values() for option in field.get("candidates", [])
                        for source in option.get("sources", [])}
    texts: dict[tuple[str, int], str] = {}
    found: set[str] = set()
    for view, key in (("original", "ocr_lines"), ("corroborating", "corroborating_ocr_lines")):
        lines = data.get(key) or []
        if any(line["source_line_index"] != position for position, line in enumerate(lines)):
            # Unexpected shape: fall back to blanking every line that is not field evidence.
            for line in lines:
                if (view, line["source_line_index"]) not in protected:
                    texts[(view, line["source_line_index"])] = REDACTED_LINE
            continue
        changed, values = _redact_view(lines, view, protected, medication_lines, stats)
        texts.update({(view, index): text for index, text in changed.items()})
        found |= values
    protected_texts = {text for kept in protected.values() for text in kept}
    found = {value.strip() for value in found if _spreadable(value, protected_texts)}
    for evidence in _evidence_lists(data):
        key = (evidence["view"], evidence["source_line_index"])
        text = texts.get(key, evidence["raw_text"])
        if found and text != REDACTED_LINE:
            text = _mask_values(text, found, protected.get(key, ()))
        evidence["raw_text"] = text
    if hasattr(draft, "model_dump"):
        from app.schemas import MedicationDocumentDraft

        return MedicationDocumentDraft.model_validate(data), dict(stats)
    result = data
    return result, dict(stats)


# --- long-term minimization -----------------------------------------------------------------------------------

def _source_refs(sources):
    return [{"view": source.get("view"), "index": source.get("source_line_index", source.get("index")),
             **({"confidence": source["confidence"]} if "confidence" in source else {})}
            for source in sources or [] if isinstance(source, dict)]


def minimal_field(field):
    """A field candidate without OCR text or coordinates: what was proposed, how confident, from which lines."""
    if not isinstance(field, dict):
        return field
    result = {key: field[key] for key in ("status", "candidate_value") if key in field}
    if "candidates" in field:
        result["candidates"] = [
            {**{key: option[key] for key in ("value", "ocr_value", "confidence") if key in option},
             "sources": _source_refs(option.get("sources"))}
            for option in field.get("candidates") or []]
    return result


def minimal_row(row):
    if not isinstance(row, dict):
        return row
    return {**row, "fields": {key: minimal_field(value) for key, value in (row.get("fields") or {}).items()}}


def audit_summary(draft, stats=None):
    """Content-free record of what OCR saw: counts and line indices, never text or polygons."""
    data = draft.model_dump(mode="json") if hasattr(draft, "model_dump") else draft
    classification = data.get("classification") or {}
    return {
        "format": "ocr-audit-v1",
        "classification_reason": classification.get("reason"),
        "classification_sources": _source_refs(classification.get("sources")),
        "ocr_line_count": len(data.get("ocr_lines") or []),
        "corroborating_line_count": len(data.get("corroborating_ocr_lines") or []),
        "unassigned_line_count": len(data.get("unassigned_source_line_indices") or []),
        "redaction": dict(stats) if stats is not None else _mask_counts(data),
    }


def _mask_counts(data):
    lines = [*(data.get("ocr_lines") or []), *(data.get("corroborating_ocr_lines") or [])]
    return {"blanked_lines": sum(line.get("raw_text") == REDACTED_LINE for line in lines),
            "masked_lines": sum(line.get("raw_text") != REDACTED_LINE and "〔" in (line.get("raw_text") or "")
                                for line in lines)}


def has_raw_ocr(value):
    """True when a stored JSON value still carries OCR text or coordinates."""
    if isinstance(value, dict):
        return any(key in ("raw_text", "polygon") or has_raw_ocr(item) for key, item in value.items())
    if isinstance(value, list):
        return any(has_raw_ocr(item) for item in value)
    return False


def minimal_draft_structure(structure):
    """A review draft structure without OCR text or coordinates (used for live drafts and legacy rows)."""
    result = dict(structure)
    result["rows"] = [minimal_row(row) for row in structure.get("rows") or []]
    if structure.get("prescription"):
        result["prescription"] = {key: minimal_field(value) for key, value in structure["prescription"].items()}
    if "ocr_evidence" in result:
        result["ocr_audit"] = audit_summary(result.pop("ocr_evidence") or {})
    return result


def minimal_source_candidates(candidates):
    """A prescription_source_rows payload without OCR text or coordinates."""
    if not isinstance(candidates, dict):
        return candidates
    if candidates.get("format") == "ocr-audit-v1":
        return candidates
    if candidates.get("format") == "ocr-evidence-v1":
        return audit_summary(candidates.get("evidence") or {})
    if candidates.get("format") == "reviewed-v1":
        return {**candidates, "ocr": minimal_row(candidates.get("ocr"))}
    return {key: minimal_field(value) for key, value in candidates.items()}


def scrub_stored_ocr(session_factory=None, *, limit=500):
    """Rewrite rows that still hold OCR text or coordinates, e.g. after restoring an older backup."""
    from sqlalchemy import String, cast, or_, select

    from app.database import transaction
    from app.models import MedicationReviewDraft, PrescriptionSourceRow

    changed = 0
    with transaction(session_factory) as session:
        for model, column, rewrite in ((PrescriptionSourceRow, PrescriptionSourceRow.candidates,
                                        minimal_source_candidates),
                                       (MedicationReviewDraft, MedicationReviewDraft.structure,
                                        minimal_draft_structure)):
            text = cast(column, String)
            rows = session.scalars(select(model).where(or_(text.like('%"raw_text"%'), text.like('%"polygon"%'),
                                                           text.like('%"ocr_evidence"%')))
                                   .limit(limit).with_for_update(skip_locked=True)).all()
            for row in rows:
                attribute = column.key
                setattr(row, attribute, rewrite(getattr(row, attribute)))
                changed += 1
    return changed
