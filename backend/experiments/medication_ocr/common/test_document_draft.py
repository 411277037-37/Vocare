"""Use fictional PaddleOCR line fixtures to exercise the actual routing adapter."""
import unittest

from backend.experiments.medication_ocr.common.document_draft import FIELDS, build_draft, medication_rows
from backend.experiments.medication_ocr.common.test_recognize_medication_document import list_header
from backend.experiments.medication_ocr.medication_bag.test_extract_fields import line
from backend.experiments.medication_ocr.prescription.test_extract_prescription import header


def draft(records, secondary=None):
    def image(values):
        return {"image": "fictional.png", "lines": values}
    return build_draft(image(records), second_view=image(secondary) if secondary is not None else None)


def list_row(y, name, strength="5 mg", dose="1 錠", confidence=.99):
    return [line(value, 12 + i * 200, y, confidence=confidence if i == 2 else .99)
            for i, value in enumerate((name, strength, dose, "每日一次", "7 錠"))]


class DraftTest(unittest.TestCase):
    def test_bag_single_and_multiple_with_identical_seven_field_contract(self):
        records = [line("藥袋", 12, 0)]
        for i, name in enumerate(("虛構晨錠", "虛構暮錠")):
            y = 65 + i * 155
            records.extend([line(f"藥名：{name}", 12, y), line("每次劑量：1 錠", 12, y + 40),
                            line("服用頻率：每日一次", 12, y + 80)])
        for count in (1, 2):
            result = draft(records[:1 + count * 3])
            self.assertEqual(result["document_type"], "medication_bag")
            self.assertEqual(result["suggested_purpose"], "medication_management")
            self.assertIsNone(result["confirmed_purpose"])
            self.assertIsNone(result["prescription"])
            self.assertEqual(len(result["medications"]), count)
            for row in result["medications"]:
                self.assertEqual(tuple(row["fields"]), FIELDS)
                self.assertIsNone(row["fields"]["route"]["candidate_value"])
                self.assertTrue(all(field["confirmed_value"] is None for field in row["fields"].values()))

    def test_parallel_bag_keeps_rows_distinct_with_a_second_view(self):
        records = [line("藥袋", 12, 0)]
        for x, name, quantity in ((12, "虛構甲", 1), (410, "虛構乙", 2)):
            records.extend([line(f"藥名：{name}", x, 100),
                            line(f"每次劑量：{quantity}錠", x, 160),
                            line(f"服用頻率：每日{quantity}次", x, 220)])
        second = [dict(record) for record in records]
        result = draft(records, second)
        self.assertEqual([row["fields"]["dosage"]["candidate_value"] for row in result["medications"]],
                         ["1錠", "2錠"])

    def test_list_does_not_merge_same_name_different_strength(self):
        records = [line("用藥清單", 12, 0), *list_header(),
                   *list_row(110, "虛構甲", "5 mg"), *list_row(167, "虛構甲", "10 mg", "2 錠")]
        self.assertEqual(len(draft(records[:11])["medications"]), 1)
        result = draft(records)
        self.assertEqual(result["document_type"], "medication_list")
        self.assertEqual([row["fields"]["strength"]["candidate_value"] for row in result["medications"]],
                         ["5 mg", "10 mg"])
        second_dose = result["medications"][1]["fields"]["dosage"]
        self.assertEqual(second_dose["candidate_value"], "2 錠")
        source = next(item for item in second_dose["candidates"][0]["sources"] if item["raw_text"] == "2 錠")
        self.assertEqual(source, {"view": "original", "source_line_index": 13, "raw_text": "2 錠",
                                  "polygon": records[13]["polygon"], "confidence": .99})

    def test_low_confidence_stays_empty_even_when_corroborated(self):
        first = [line("用藥清單", 12, 0), *list_header(), *list_row(115, "虛構甲", confidence=.83)]
        second = [line("用藥清單", 12, 0), *list_header(), *list_row(115, "虛構甲")]
        result = draft(first, second)
        dosage = result["medications"][0]["fields"]["dosage"]
        self.assertEqual(dosage["status"], "low_confidence")
        self.assertIsNone(dosage["candidate_value"])
        self.assertEqual({item["sources"][0]["view"] for item in dosage["candidates"]},
                         {"original", "corroborating"})

    def test_conflicting_second_view_dose_is_kept_only_as_evidence(self):
        first = [line("用藥清單", 12, 0), *list_header(), *list_row(115, "虛構甲")]
        second = [line("用藥清單", 12, 0), *list_header(), *list_row(115, "虛構甲", dose="2 錠")]
        field = draft(first, second)["medications"][0]["fields"]["dosage"]
        self.assertIsNone(field["candidate_value"])
        self.assertEqual(field["status"], "conflict")
        self.assertEqual({item["value"] for item in field["candidates"]}, {"1 錠", "2 錠"})

    def test_conflicting_document_types_leave_only_manual_entry(self):
        primary = [line("用藥清單", 12, 0), *list_header(), *list_row(115, "虛構甲")]
        result = draft(primary, [line("收據", 12, 0)])
        self.assertEqual(result["document_type"], "unknown")
        self.assertEqual(result["classification"]["reason"], "conflicting_ocr_views")
        self.assertEqual(result["medications"], [])
        self.assertTrue(result["manual_entry_allowed"])

    def test_unattached_cells_are_not_borrowed_from_another_row(self):
        records = [line("用藥清單", 12, 0), *list_header(),
                   line("虛構甲", 12, 110), line("5 mg", 212, 110),
                   line("9 錠", 412, 160), *list_row(210, "虛構乙", dose="2 錠")]
        result = draft(records)
        self.assertIsNone(result["medications"][0]["fields"]["dosage"]["candidate_value"])
        self.assertIn(8, result["unassigned_source_line_indices"])
        self.assertEqual(result["medications"][1]["fields"]["dosage"]["candidate_value"], "2 錠")

    def test_shared_body_evidence_is_not_promoted_to_either_row(self):
        lines = [line("虛構甲", 12, 110), line("虛構乙", 12, 210), line("1 錠", 412, 160)]
        def field(value, index):
            return {"value": value, "status": "extracted", "candidates": [
                {"text": value, "confidence": .99, "source_line_indices": [index]},
            ]}
        extracted = {"medications": [{"name": field(name, i), "dosage": field("1 錠", 2)}
                                     for i, name in enumerate(("虛構甲", "虛構乙"))]}
        rows = medication_rows(extracted, lines, [], .90)
        self.assertEqual([row["fields"]["dosage"]["status"] for row in rows], ["row_unverified"] * 2)
        self.assertTrue(all(row["fields"]["dosage"]["candidate_value"] is None for row in rows))

    def test_prescription_metadata_and_pickup_dates_are_evidence_only(self):
        title, *headers = header(title="慢性病連續處方箋")
        for record in headers:
            for point in record["polygon"]:
                point[1] += 200
        records = [title, line("開立日期：民國115年11月20日", 12, 45),
                   line("可領藥次數：3次", 12, 90),
                   line("領藥期間：2026/12/01至2026/12/31", 12, 135), *headers]
        result = draft(records)
        self.assertEqual(result["document_type"], "prescription")
        self.assertEqual(result["suggested_purpose"], "pickup_management")
        meta = result["prescription"]
        self.assertEqual(meta["issued_date"]["candidate_value"], "2026-11-20")
        self.assertEqual(meta["prescription_type"]["candidate_value"], "chronic_refill")
        self.assertEqual(meta["pickup_count"]["candidate_value"], 3)
        self.assertEqual(meta["pickup_window_start"]["candidate_value"], "2026-12-01")
        self.assertEqual(meta["pickup_window_end"]["candidate_value"], "2026-12-31")
        for key in ("planned_pickup_date", "actual_pickup_date", "pickup_status", "picked_up_count"):
            self.assertIsNone(meta[key]["candidate_value"])
        self.assertEqual(meta["pickup_window_start"]["candidates"][0]["sources"][0]["source_line_index"], 3)

    def test_invalid_low_confidence_and_conflicting_pickup_values(self):
        title, *headers = header()
        for record in headers:
            for point in record["polygon"]:
                point[1] += 220
        records = [title, line("開立日期：2026-02-30", 12, 40),
                   line("已領藥次數：2", 12, 70, confidence=.80),
                   line("預定領藥日期：2026-12-01", 12, 100),
                   line("預定領藥日期：2026-12-02", 12, 130), *headers]
        meta = draft(records)["prescription"]
        expected = {"issued_date": "unconfirmed", "picked_up_count": "low_confidence",
                    "planned_pickup_date": "conflict"}
        for field, status in expected.items():
            self.assertEqual(meta[field]["status"], status)
            self.assertIsNone(meta[field]["candidate_value"])
            self.assertTrue(meta[field]["candidates"])

    def test_unknown_and_receipt_leave_only_manual_entry(self):
        body = [line("藥名：虛構甲", 12, 110), line("每次劑量：1 錠", 12, 150)]
        for heading, kind in (("收據", "receipt_detail"), ("臨時清單", "unknown")):
            result = draft([line(heading, 12, 0), *body])
            self.assertEqual(result["document_type"], kind)
            self.assertEqual(result["medications"], [])
            self.assertIsNone(result["suggested_purpose"])
            self.assertTrue(result["manual_entry_allowed"])
            self.assertTrue(result["requires_confirmation"])


if __name__ == "__main__":
    unittest.main()
