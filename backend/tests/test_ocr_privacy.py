"""Synthetic personal data on a PaddleOCR-shaped draft: masked before storage, medication and pickup data kept.

Every name, number and address below is invented.
"""
import json

import pytest

from app.ocr_privacy import (REDACTED_LINE, audit_summary, has_raw_ocr, mask_identifiers, minimal_draft_structure,
                             minimal_source_candidates, redact_draft)
from app.schemas import MedicationDocumentDraft

# (text, left, top, right) on a 600-wide page, 14 px line height.
LAYOUT = [
    ("慢性病連續處方箋", 200, 10, 400),           # 0 classification heading
    ("姓名", 10, 40, 50), ("王小明", 70, 40, 130),  # 1-2 label cell + value cell on the same row
    ("身分証號：A12345678O", 10, 60, 260),         # 3 OCR typo in the label and O for 0 in the ID
    ("電詁", 10, 80, 50), ("0912 345 678", 70, 80, 220),  # 4-5 typo label, value to its right
    ("地扯：新北市板橋區文化路一段5號", 10, 100, 330),  # 6
    ("病例號 00123456", 10, 120, 200),              # 7
    ("陳美玉", 400, 40, 460),                      # 8 unlabeled name in the header
    ("林志安先生 收", 400, 60, 520),                # 9 honorific
    ("02-2345-6789", 400, 80, 540),               # 10 unlabeled landline
    ("B223456789", 400, 100, 540),                # 11 unlabeled ID
    ("台北市大安區信義路三段100號5樓", 300, 120, 590),  # 12 unlabeled address
    ("開立日期 115/12/04", 10, 240, 220),           # 13 pickup field evidence
    ("可領藥次數 3次", 10, 260, 200),               # 14 pickup field evidence
    ("醫師", 10, 280, 50), ("林大同", 70, 280, 130),  # 15-16 prescriber
    ("藥師叮嚀：飯後服用", 300, 280, 500),           # 17 label line whose value is also a frequency
    ("Patient: John Smith", 10, 300, 300),        # 18
    ("Tel: (02) 2345-6789", 300, 300, 590),       # 19
    ("利普妥 10mg 1錠 每日一次 28", 10, 400, 400),   # 20 medication row (利 is also a surname)
    ("王小明 普拿疼 500mg", 10, 420, 300),          # 21 medication row that starts with the patient's name
    ("飯後服用", 320, 420, 400),                    # 22 frequency of row 2
    ("健保代碼 AC58197100", 10, 440, 300),          # 23 NHI drug code: two letters + eight digits
    ("林可黴素 250mg", 10, 460, 200),               # 24 drug line no field was read from
    ("請王小明按時服藥", 10, 480, 200),              # 25 the labeled name quoted elsewhere
    ("每日最多 4 次，間隔 6 小時", 10, 500, 300),     # 26 dosing numbers
]
SECRETS = ("王小明", "A12345678O", "A123456780", "0912 345 678", "文化路", "00123456", "陳美玉", "林志安",
           "2345-6789", "B223456789", "信義路", "林大同", "John Smith")


def line(index, view="original"):
    text, left, top, right = LAYOUT[index]
    return {"view": view, "source_line_index": index, "raw_text": text, "confidence": 0.95,
            "polygon": [[left, top], [right, top], [right, top + 14], [left, top + 14]]}


def field(value, *indices, ocr_value=None):
    option = {"value": value, "confidence": 0.95, "sources": [line(i) for i in indices]}
    if ocr_value is not None:
        option["ocr_value"] = ocr_value
    return {"candidate_value": value, "confirmation_status": "pending", "status": "extracted",
            "candidates": [option]}


def draft(corroborating=False):
    medications = [
        {"row_id": 1, "fields": {"name": field("利普妥", 20), "strength": field("10mg", 20), "dosage": field("1錠", 20),
                                 "frequency": field("每日一次", 20), "quantity": field("28", 20)}},
        {"row_id": 2, "fields": {"name": field("普拿疼", 21), "strength": field("500mg", 21),
                                 "frequency": field("飯後服用", 22)}},
    ]
    prescription = {"issued_date": field("2026-12-04", 13, ocr_value="115/12/04"),
                    "pickup_count": field(3, 14, ocr_value="3次")}
    lines = [line(i) for i in range(len(LAYOUT))]
    return MedicationDocumentDraft(
        schema_version=1, image="document.png", document_type="prescription",
        classification={"reason": "prescription_heading", "sources": [line(0)]},
        suggested_purpose="pickup_management", requires_confirmation=True, manual_entry_allowed=True,
        medications=medications, prescription=prescription, warnings=[], ocr_lines=lines,
        corroborating_ocr_lines=[line(i, "corroborating") for i in range(len(LAYOUT))] if corroborating else [],
        unassigned_source_line_indices=[1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 15, 16, 17, 18, 19, 23, 24, 25, 26])


def texts(result, view="ocr_lines"):
    return [item.raw_text for item in getattr(result, view)]


@pytest.mark.parametrize("corroborating", [False, True])
def test_labeled_unlabeled_and_misread_personal_data_is_masked_everywhere(corroborating):
    result, stats = redact_draft(draft(corroborating))
    dumped = result.model_dump_json()
    for secret in SECRETS:
        assert secret not in dumped, secret
    lines = texts(result)
    for index in (1, 2, 3, 4, 5, 6, 7, 8, 12, 15, 16, 17, 18, 19):
        assert lines[index] == REDACTED_LINE, (index, lines[index])
    assert lines[9] == "〔姓名〕 收" and lines[10] == "〔電話〕" and lines[11] == "〔證號〕"
    assert lines[25] == "請〔個資〕按時服藥"
    if corroborating:
        second = texts(result, "corroborating_ocr_lines")
        # No field was read from the second view, so its copy of row 21 is masked by value, not by token.
        assert second[:21] == lines[:21] and second[22:] == lines[22:] and second[21] == "〔個資〕 普拿疼 500mg"
    assert stats["labelled_line"] >= 8 and stats["unlabelled_name"] >= 2 and stats["address"] >= 1


def test_medication_and_pickup_data_is_never_masked():
    original = draft()
    result, _ = redact_draft(original)
    for before, after in zip(original.medications, result.medications):
        assert {k: v.candidate_value for k, v in before.fields.items()} == \
               {k: v.candidate_value for k, v in after.fields.items()}
    assert result.prescription["issued_date"].candidate_value == "2026-12-04"
    assert result.prescription["issued_date"].candidates[0].ocr_value == "115/12/04"
    assert result.prescription["pickup_count"].candidate_value == 3
    lines = texts(result)
    assert lines[0] == "慢性病連續處方箋"
    assert lines[13] == "開立日期 115/12/04" and lines[14] == "可領藥次數 3次"
    assert lines[20] == "利普妥 10mg 1錠 每日一次 28"
    assert lines[21].endswith(" 普拿疼 500mg") and "王小明" not in lines[21]
    assert lines[22] == "飯後服用"            # the frequency survives although 「藥師叮嚀：飯後服用」 was blanked
    assert lines[23] == "健保代碼 AC58197100" and lines[24] == "林可黴素 250mg"
    assert lines[26] == "每日最多 4 次，間隔 6 小時"
    # The same evidence quoted inside a field candidate reads the same.
    assert result.medications[1].fields["name"].candidates[0].sources[0].raw_text == lines[21]


def test_redaction_is_idempotent_and_leaves_the_input_untouched():
    original = draft()
    once, _ = redact_draft(original)
    twice, _ = redact_draft(once)
    assert once == twice
    assert original.ocr_lines[2].raw_text == "王小明"


def test_identifier_masks_spare_drug_strengths_codes_and_dates():
    assert mask_identifiers("A123456789 0912-345-678 (02)2345-6789 me@example.com 12345678") == \
        "〔證號〕 〔電話〕 〔電話〕 〔電子郵件〕 〔數字〕"
    for keep in ("500 mg", "0.25mg", "AC58197100", "BC23456100", "115/12/04", "2026-12-04", "每日 3 次 28 錠",
                 "A0123456789X"):
        assert mask_identifiers(keep) == keep, keep
    assert mask_identifiers("12345678", long_numbers=False) == "12345678"


def test_stored_forms_carry_no_ocr_text_or_coordinates():
    result, stats = redact_draft(draft())
    audit = audit_summary(result, stats)
    assert audit["format"] == "ocr-audit-v1" and audit["ocr_line_count"] == len(LAYOUT)
    assert audit["classification_sources"] == [{"view": "original", "index": 0, "confidence": 0.95}]
    structure = {"rows": [{"ocr_index": 1, "row_id": "x", "fields": {
        key: value.model_dump(mode="json") for key, value in draft().medications[0].fields.items()}}],
        "prescription": None, "ocr_evidence": draft().model_dump(mode="json")}
    minimal = minimal_draft_structure(structure)
    assert not has_raw_ocr(minimal) and "ocr_evidence" not in minimal
    assert minimal["rows"][0]["fields"]["name"]["candidates"][0]["sources"] == [{"view": "original", "index": 20,
                                                                                "confidence": 0.95}]
    assert minimal_source_candidates(audit) == audit  # an audit row is already minimal and reads back whole
    legacy = {"format": "ocr-evidence-v1", "evidence": draft().model_dump(mode="json")}
    assert not has_raw_ocr(minimal_source_candidates(legacy))
    reviewed = {"format": "reviewed-v1", "ocr": structure["rows"][0], "confirmed": {"name": "利普妥"}}
    kept = minimal_source_candidates(reviewed)
    assert not has_raw_ocr(kept) and kept["confirmed"] == {"name": "利普妥"}
    assert kept["ocr"]["fields"]["name"]["candidate_value"] == "利普妥"
    for secret in SECRETS:
        assert secret not in json.dumps([audit, minimal, kept], ensure_ascii=False)


def _plain_draft(rows):
    lines = [{"view": "original", "source_line_index": i, "raw_text": text, "confidence": .9,
              "polygon": [[x, y], [x + 120, y], [x + 120, y + 14], [x, y + 14]]} for i, (text, x, y) in enumerate(rows)]
    return {"schema_version": 1, "image": "x.png", "document_type": "medication_bag",
            "classification": {"reason": "synthetic", "sources": []}, "suggested_purpose": None,
            "requires_confirmation": True, "manual_entry_allowed": True, "medications": [], "prescription": None,
            "warnings": [], "ocr_lines": lines, "corroborating_ocr_lines": [], "unassigned_source_line_indices": []}


def test_layout_separates_lone_names_from_drug_names_in_table_rows():
    rows = [("示範藥袋", 200, 0), ("康肯", 10, 300), ("1錠", 200, 300), ("方吉", 10, 320), ("每日一次", 200, 320),
            ("陳美玉", 10, 500), ("林小姐 請於飯後服用", 10, 520), ("黃先生", 10, 540), ("領藥人 張簡志豪", 10, 560),
            ("孕婦及肝病患者慎用", 10, 580), ("如有不適請洽醫師", 10, 600), ("門診時間 08:00-12:00", 10, 620),
            ("有效期限 2027/05/31", 10, 640), ("生曰 1950/01/02", 10, 660), ("手机 0987654321", 10, 680),
            ("Name: Wang Da-Ming", 10, 700), ("Amlodipine 5mg", 10, 720)]
    result, _ = redact_draft(_plain_draft(rows))
    out = [line["raw_text"] for line in result["ocr_lines"]]
    kept = {0, 1, 2, 3, 4, 9, 10, 11, 12, 16}
    assert [out[i] for i in sorted(kept)] == [rows[i][0] for i in sorted(kept)]
    assert out[5] == out[7] == out[8] == out[13] == out[14] == out[15] == REDACTED_LINE
    assert out[6] == "〔姓名〕 請於飯後服用"
