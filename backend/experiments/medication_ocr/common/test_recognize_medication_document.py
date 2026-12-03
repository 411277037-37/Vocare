import unittest

from backend.experiments.medication_ocr.common.recognize_medication_document import (
    extract_image, extract_with_second_view,
)
from backend.experiments.medication_ocr.medication_bag.test_extract_fields import line


def document(*records):
    return extract_image({"image": "fixture.png", "lines": list(records)})


def list_header():
    return [line(label, 12 + i*200, 55, width=115)
            for i, label in enumerate(("藥品名稱", "規格", "每次劑量", "服用頻率", "總量"))]


class MedicationDocumentTest(unittest.TestCase):
    def test_conflicting_titles_veto_even_with_valid_table(self):
        table = list_header() + [line("虛構錠", 12, 115), line("1錠", 412, 115)]
        for text in ("收據", "藥袋", "處方箋"):
            result = document(line(text, 12, 0), line("用藥清單", 310, 0), *table)
            self.assertEqual(result["document_type"], "unknown")
            self.assertEqual(result["medications"], [])

    def test_cropped_or_low_confidence_prescription_not_forced(self):
        table = list_header()
        for title in ("領藥期間", "本頁為處方箋補充說明"):
            self.assertEqual(document(line(title, 12, 0), *table)["document_type"], "unknown")
        result = document(line("處方箋", 12, 0, confidence=.83), *table)
        self.assertEqual(result["document_type"], "unknown")

    def test_no_title_bag_content_and_receipt_are_not_routed_to_bag(self):
        body = [line("藥名：虛構甲", 12, 65), line("用法：每天兩次，每次1錠", 12, 110)]
        self.assertEqual(document(*body)["medications"], [])
        self.assertEqual(document(line("收據", 12, 0), *body)["document_type"], "receipt_detail")
        result = document(line("藥袋", 12, 0), *body)
        self.assertEqual(result["document_type"], "medication_bag")

    def test_split_title_and_number_unit_keep_original_provenance(self):
        start = [line("用藥", 12, 0, width=40), line("清單", 56, 0, width=40)]
        body = [line("虛構甲", 12, 110), line("5 mg", 212, 110),
                line("2", 412, 110, width=20), line("錠", 437, 110, width=30),
                line("每日一次", 612, 110)]
        result = document(*start, *list_header(), *body)
        self.assertEqual(result["lines"], start + list_header() + body)
        self.assertEqual(result["document_type"], "medication_list")
        self.assertTrue({0, 1} <= set(result["classification_source_line_indices"]))
        dosage = result["medications"][0]["dosage"]
        self.assertEqual(dosage["value"], "2 錠")
        self.assertTrue({9, 10} <= set(dosage["candidates"][0]["source_line_indices"]))
        body[3]["confidence"] = .86
        dosage = document(*start, *list_header(), *body)["medications"][0]["dosage"]
        self.assertIsNone(dosage["value"])
        self.assertEqual(dosage["status"], "low_confidence")

    def test_two_tagged_merged_cells_retain_both_boxes(self):
        records = [
            line("用藥清單", 12, 0), *list_header(), line("虛構甲", 12, 115),
            line("規格：5 mg", 212, 115, width=75),
            line("劑量：2錠", 294, 115, width=90), line("每日一次", 612, 115),
        ]
        row, = document(*records)["medications"]
        self.assertEqual(row["strength"]["value"], "5 mg")
        self.assertEqual(row["dosage"]["value"], "2錠")
        self.assertTrue({7, 8} <= set(row["dosage"]["candidates"][0]["source_line_indices"]))

    def test_no_reassembly_across_table_boundary_or_different_rows(self):
        for x, y in [(486, 110), (435, 173)]:
            result = document(line("用藥清單", 12, 0), *list_header(),
                              line("虛構甲", 12, 110), line("2", 412, 110, width=20),
                              line("錠", x, y, width=20))
            self.assertTrue(all(r["dosage"]["value"] is None for r in result["medications"]))

    def test_second_view_agrees_on_amount_and_location(self):
        def view(dose, confidence, y=115):
            records = [line("用藥清單", 12, 0), *list_header(),
                       line("虛構甲", 12, y), line("5 mg", 212, y),
                       line(dose, 412, y, confidence=confidence), line("每日一次", 612, y)]
            return {"image": "fixture.png", "lines": records}

        primary = view("2錠", .85)
        for secondary, expected in ((view("2錠", .97), "2錠"), (view("3錠", .97), None),
                                    (view("2錠", .87), None), (view("2錠", .97, 170), None)):
            with self.subTest(secondary=secondary):
                row, = extract_with_second_view(primary, secondary, .90)["medications"]
                self.assertEqual(row["dosage"]["value"], expected)
                self.assertEqual("corroborating_candidates" in row["dosage"], expected is not None)

    def test_parallel_bag_requires_a_matching_second_view(self):
        def view(first_name):
            records = [line("藥袋", 12, 0)]
            for x, name, amount in ((12, first_name, 1), (410, "虛構乙", 2)):
                records.extend([line(f"藥名：{name}", x, 100),
                                line(f"每次劑量：{amount}錠", x, 160),
                                line(f"服用頻率：每日{amount}次", x, 220)])
            return {"image": "fixture.png", "lines": records}

        primary = view("虛構甲")
        rows = extract_with_second_view(primary, view("虛構丙"), .90)["medications"]
        self.assertIsNone(rows[0]["name"]["value"])
        self.assertIsNone(rows[0]["dosage"]["value"])
        self.assertIsNone(rows[1]["dosage"]["value"])
        rows = extract_with_second_view(primary, view("虛構甲"), .90)["medications"]
        self.assertEqual(rows[1]["dosage"]["value"], "2錠")


if __name__ == "__main__":
    unittest.main()
